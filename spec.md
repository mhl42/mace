# MACE — Multi-Agent Context Engine

**MVP specification · Implementation baseline · updated 2026-12-19**

**Implementation authorization:** The owner requested implementation on 2026-10-23. The application is now implemented in this repository. See [implementation notes](docs/concepts/architecture.md) for concrete dependency versions, conservative byte-v1 budgets, native converter choices, and initial limits, and [validation](docs/development/validation.md) for tested coverage and remaining release checks. This specification remains the target behavior; implementation does not imply every release acceptance criterion has been independently certified.

## 1. Purpose

MACE is a local service that turns documents and URLs into persistent, interconnected knowledge bases. One person manages named projects through a browser. Multiple AI agents use a local Model Context Protocol (MCP) interface to discover, retrieve, and contribute context to those projects.

The knowledge lives in ordinary Markdown files using the Open Knowledge Format (OKF). Users can read, edit, copy, and back up their knowledge independently of MACE. The system follows the Karpathy-style wiki workflow: retain source material, synthesize reusable concepts, connect related knowledge, and maintain an index and change log.

“Multi-agent” means multiple independent agent clients can share durable context safely. The MVP does not need an autonomous agent swarm or a task-orchestration framework. Messages between agents (section 9) carry requests between chats the owner opened; MACE starts, plans and supervises no agents.

## 2. Scope and decisions

| Area | Implementation scope |
| --- | --- |
| User model | One local owner; multiple agent clients acting for that owner. |
| Hosting | One localhost service serving the UI, application API, and MCP endpoint, with Linux and macOS user-service installers. |
| Projects | Create, name, rename, archive, export, and restore separate knowledge bases. |
| Knowledge storage | One portable OKF v0.2 bundle per project; Markdown remains authoritative. |
| Confidential documents | Named owner-scoped encrypted vaults with independent passphrases, optional PDF/OCR/model field extraction, encrypted backups, and approved agent imports/disclosures. |
| Ingestion | File uploads and public HTTP(S) URLs; extraction followed by model-assisted wiki synthesis through the provider selected in Settings. |
| Synthesis provider | OpenAI, Anthropic (Claude), or a local OpenAI-compatible server (for example LM Studio or Ollama), with its API key or server URL and the model configured in UI Settings. Keys stay server-side. |
| Reading and editing | Search, project tree, Markdown reader, citations, backlinks, raw Markdown editor, preview, and conflict handling. Each concept page keeps a bounded local history with the actor of each change; the owner can inspect, restore, or delete earlier versions. |
| Agent interface | Streamable HTTP MCP, including read/search/context tools and controlled page/source writes. |
| Search | Local full-text search and link traversal. Embeddings are deferred. |
| Automatic updates | Publish validated ingestion results automatically; preserve human edits and surface conflicts for review. |
| Suggested stack | Python/FastAPI backend, official Python MCP SDK, SQLite, React/TypeScript UI, pluggable document converters. |
| Repository | Public `mhl42/mace`, containing the application, specification, tests, and documentation. |

The table describes the local service as built. Version 1 adds a server setup with organisations, roles, single sign-on and remote MCP (section 12.1, decided on 2026-12-30, not built yet). Semantic retrieval is also planned for v1, and broader connectors for later.

## 3. Main user journeys

1. **Set up:** Start MACE, pair the browser with the local service, choose a synthesis provider in Settings (OpenAI, Anthropic, or a local OpenAI-compatible server), enter its API key or server URL, select a model, and test the connection. Reading and manual editing work without a key.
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
| Revision | A hash of the current page bytes, used to reject stale writes. Earlier versions are kept separately in the page's bounded history (§8). |
| Context pack | Bounded retrieval result containing current concept passages and provenance for an agent. |
| Principal/client | Local owner plus a distinct credential and attribution label for each connected agent. |
| Vault | A named, owner-scoped encrypted collection with its own passphrase, recovery key, documents, and catalog outside project wikis. |
| Vault document | Encrypted original bytes plus encrypted title, filename, tags, and optional confidential fields. |
| Vault access request | Expiring, connection-bound request for an explicitly approved disclosure; requests and responses exist only in process memory. |
| Vault import request | Expiring, connection-bound file and field suggestions supplied by an agent with the `vault` capability for browser review, encryption, and storage in a chosen vault. |

Every knowledge page, source, job, search, and mutation is scoped to a project ID. There is no process-wide “current project” for MCP calls. A UI-selected project is only browser state. A project is the unit of ownership and access, and content is never copied between projects. Vault operations are owner-scoped and independent of project selection; ordinary knowledge permissions never grant automatic access to vault contents.

### 4.1 Connections between projects

Projects are isolated unless the owner connects them. Each project has a switch, **Connect with other projects**, off by default. Only connected, non-archived projects take part in anything that spans projects: they are the only ones ever sent to the model together, and the only ones in connections, topics, conflicts, cross-project search and context, and the workspace graph. Turning the switch off hides the project from all of these at once and keeps the records, so turning it on again restores them. Default search, context and synthesis stay within one project.

| Entity | Meaning |
| --- | --- |
| Cross-project link | A Markdown link `mace://<project-id>/<concept-id>` in a page. It renders with a chip naming the other project and opens the page there. A target the reader cannot see (missing, not connected, archived, or outside an agent's scope) renders as plain text with “(outside this project)”, or “(outside this bundle)” in an import without the target. When the target page moves or a merge retires it, MACE rewrites the link in the linking project as `mace:system`. |
| Connection | A relation between a page of one connected project and a page of another (`same_topic`, `part_of`, `depends_on`, `refines`, `contradicts`), with a topic name and a quote from each page. **Find connections** proposes them; they live in the workspace layer in SQLite, not in page files, and only those the owner accepts count. Accepting can also add a See also link to both pages through the normal page write path, as a proposal on a protected page. |
| Topic | A name that accepted connections share. The topic index groups the pages on each topic by project. |
| Conflict | Two claims on one topic, from pages of different projects, that cannot both be true as stated: both claims, their pages, the dates of their sources, a suggested resolution and the rule behind it, and a status (`open`, `resolved`, `scoped`). |

**Find connections** (Wiki health → Connections & conflicts, owner only) first shows an estimate (candidate pairs, topics, model calls, input tokens), then runs as one workspace job. Candidate pairs come without a model, from matching titles and aliases, shared tags, shared identifiers (VAT numbers, URLs, e-mail addresses, company names) and full-text matches, at most 120 a run; pairs already proposed, accepted, or judged at the same page revisions are skipped. The model judges them in batches of up to 8 pairs, as many as fit the input budget, of the same two projects (pairs of different project pairs never share a call) and must quote a paragraph from each page; a quote that is not in the page verbatim is dropped. Then, for every accepted topic whose pages span two or more projects and changed since the last check, the model lists contradictions between projects: one call for each pair of the topic's projects that an accepted connection of the topic joins directly, given only the pages of those two projects, so whatever a conflict records (claims, summary, scope note, topic name) comes from a call that saw only the two projects it involves. A topic spanning n such pairs of projects costs n calls, or more when the pages of two projects do not fit the input budget: then less of each page is sent, and the pages are split over several calls in which every page still meets every page of the other project. A claim that is not in the page it is attributed to (case, spacing and emphasis aside) drops the conflict. MACE suggests a resolution by fixed rules and never applies one by itself: (1) when both claims can be true in different scopes, it is a scoped difference, not a conflict; (2) otherwise the newer dated source wins; (3) otherwise a primary document wins over a summary or derivative of it; (4) otherwise the owner decides. The owner resolves a conflict in Reviews, which shows what differs and asks which side is right: **This one is right** proposes a correction to the other page (a page proposal, always reviewed; accepting it resolves the conflict). The model rewrites the outdated passage from the chosen claim and MACE adds a citation of the chosen page; the passage must appear in the page exactly once and the rewrite be plain prose, otherwise the proposal is a note on the outdated page that links the chosen one. **Both are right** adds a scoped-difference note on both pages, and **Not a real conflict** closes it. Page text is sent to the model only from connected projects.

An agent never sees a connection, topic, conflict, link target or graph node that involves a project outside its scope, and does not learn that such a project exists: not its name, not its ID, not a count.

Project names are display values, not filesystem paths; renaming does not change the project ID or links. Archive is reversible and makes a project read-only. Permanent project/source deletion is deferred; the MVP favors archive, deprecation, and export.

## 5. OKF storage contract

### 5.1 Version baseline

The supplied [OKF website specification](https://okf.md/spec/) describes v0.1 Draft and points to the canonical specification, which is now v0.2. MACE proposes to write **OKF v0.2**, pinned for implementation to [canonical SPEC.md at `0b87c52`](https://github.com/GoogleCloudPlatform/open-knowledge-format/blob/0b87c52c6ef999286c745e19998fdfcd03d5dbee/SPEC.md).

The format requires typed YAML frontmatter on concept Markdown files. `index.md` and `log.md` are reserved and optional. MACE will generate both. New content uses `generated` metadata and `sources` with keyed footnotes; legacy v0.1 `timestamp` and body citations remain readable. MACE accepts unknown types and metadata, preserves them when editing, and warns about broken links rather than rejecting an otherwise valid bundle. Version upgrades require explicit migration design, not an automatic change when upstream `main` changes.

### 5.2 Proposed filesystem layout

Runtime data lives outside the source checkout. This layout illustrates project storage; see [implementation notes](docs/concepts/architecture.md) for operational files and recovery behavior.

```text
<data-dir>/
  settings.json                    # Non-secret service settings
  secrets.json                     # Owner-only permissions; never exported
  state.sqlite                     # Durable jobs/client records, the upkeep schedule + rebuildable indexes
  vault/<opaque-id>.json           # Plaintext name and browser-encrypted envelope
  vault/encrypted.json             # Legacy Personal vault, still readable
  projects/<project-id>/
    project.json                   # Name, ID, archive state, timestamps
    wiki/                          # The OKF bundle boundary
      index.md                     # Generated root index (with okf_version)
      log.md                       # Generated change log
      concepts/
        deployment-process.md
        <topic>/
          index.md                 # Generated for each topic folder
          <page>.md
      references/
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
- Every new concept page, from synthesis, the browser, the API, or an agent, goes under `concepts/`, optionally in subfolders by area, such as `concepts/companies/oak-security`. Each path part starts with a letter or digit and holds letters, digits, `.`, `_`, or `-`. A move must also target `concepts/`, which is how a page that lives elsewhere joins it. Pages that already exist elsewhere, including those in imported bundles or added on disk, keep their IDs and stay editable, and synthesis revises them under those IDs.
- Use ordinary Markdown links, preferably bundle-root paths such as `/concepts/deployment-process.md`. The UI resolves these inside the selected project. Obsidian-style `[[wikilinks]]` are not the canonical stored syntax.
- Tags have one spelling. Every write normalizes them, whoever writes the page (browser edit, agent `create_page`/`update_page`, synthesis, accepted review, move, tag merge, or bundle import): lowercase, trimmed, spaces and underscores become hyphens, repeated hyphens collapse, leading and trailing hyphens and a leading `#` are dropped, empty tags are removed, and duplicates are removed keeping the first. `Release Notes`, `release_notes`, and `#release-notes` are all stored as `release-notes`. Tag filters are normalized the same way. Pages written before this rule, or edited on disk before it, are normalized once per project at startup as one change by `mace:system` in the log (an archived project when it is unarchived). That change keeps each page's protection as it is; it is recorded in page history but is not the owner's writing. Later edits made on disk are observed as they are and normalized the next time MACE writes the page.
- The owner can merge one tag into another across a project, as one logged owner change that keeps each page's protection. MACE suggests tags that look like one tag spelled differently: singular and plural (`release`/`releases`), with or without hyphens (`follow-up`/`followup`), and small spelling differences in longer tags; tags that differ in their numbers (`2024-q1`/`2024-q2`) are never suggested.
- Keep content-derived metadata in the Markdown itself. Optional `mace` extension metadata holds stable page/source IDs, the model used, source hashes, and whether a page is protected from automatic edits.
- Generate index entries from page titles and descriptions. Keep the change log newest first, grouped under `YYYY-MM-DD` dates, with affected page links and actor attribution.
- Declare `okf_version: "0.2"` in the root index's frontmatter. Nested indexes and logs have no frontmatter; ordinary reference and concept pages have a non-empty string `type`. Read a single `verified` mapping as a one-element list, as required by the pinned format.
- No folder is named `index.md` or `log.md` (in any case), the files MACE generates, or like the file of a page. An import with such a path is refused with `VALIDATION_ERROR` naming it. A page already stored in such a folder, from before this rule or written on disk, gets a diagnostic, and that folder's index is not written; startup does not fail.
- Frontmatter nests at most 32 levels of mappings and lists, the top mapping included. Writes, agent proposals and imports refuse a deeper page with `VALIDATION_ERROR` (an import names the page). A stored page beyond the limit, from before it or written on disk, gets a diagnostic at the next start and is skipped by moves and other whole-project passes until repaired.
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
  by: mace/0.2.0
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

### 5.5 Verifying pages

Verification is the owner's statement that a page's content is correct. Only the owner verifies, with **Mark as verified** in the browser (`POST /api/projects/{id}/verification` with the page's `concept_id` and the `expected_revision` the browser shows), or by accepting a review proposal with **Also mark accepted pages as verified** ticked (`mark_verified: true`). No MCP tool verifies, and an agent cannot carry a verification in the text it writes.

- **Record.** Verifying appends `{by: mace/owner, at: <time>, content: <fingerprint>}` to the page's `verified` list, replacing any earlier MACE-issued record, and removes `mace.verification_stale`. The fingerprint is a SHA-256 digest of the frontmatter without `verified` and `mace`, with tags in their normalized spelling, plus the body: what the page says, not its protection, its tag spelling, or other MACE bookkeeping. The record lives in the Markdown, so it travels with exports and imports; in an imported archive it is the exporting owner's statement, which the importing owner accepts by importing it. Verifying changes only metadata; it is a new page revision with the history message "Mark as verified". A stale browser revision returns the usual conflict, so the owner cannot verify a version they have not seen.
- **Status.** Every page has one status, shown in page reads, listings, and search results, and usable as a filter (`verification=verified|stale|unverified`, combinable with the `tags` filters):
  - `verified`: a MACE-issued record whose fingerprint matches the current content; or, for pages written before this feature or imported, a hand-written `verified` entry with no stale flag (shown as an asserted verification, not authenticated identity). Import turns MACE-issued records into assertions (`by: imported:mace/owner`, no fingerprint): anyone can compute a fingerprint, so a record in a bundle proves nothing about who read the page, including a bundle exported from this installation.
  - `stale`: the page was verified, but its content changed since. This includes a page whose MACE-issued record no longer matches (for example an edit on disk) and a page flagged `mace.verification_stale`.
  - `unverified`: neither.
- **What makes a page stale.** Any write to a verified page: the owner's own edit or restore, an agent's `create_page` or `update_page`, and an ingestion or accepted proposal (unless accepted with **Also mark accepted pages as verified**). Each removes MACE-issued records and sets `mace.verification_stale`, even when the writer copied the record into its text or left `verified` out. An outside edit to the file is stale because the fingerprint no longer matches. Moving a page and the link rewrites that a move or merge makes in other pages change only links, and merging one tag into another only relabels pages, so they keep a current verification. Tag normalization on write never affects the fingerprint.
- **Renewal.** Verifying a stale page again replaces the old record and clears the stale flag; imported or hand-written entries stay in the list. Renewal is always an explicit owner act; nothing renews automatically.
- **Protection.** Verification does not change protection. A verified automatic page stays under automatic management: a later ingestion may still update it, which makes it stale, and the owner re-verifies or protects it. A protected page stays protected. Protecting, unprotecting, or verifying a page does not make it stale. Verifying is a judgement about content, not the owner's writing, and only the owner's writing protects a page (§6.3).

## 6. Ingestion and knowledge synthesis

### 6.1 Document and URL coverage

“Any format” is the product direction. The MVP uses an extensible converter interface and the acceptance matrix below; it must not claim universal conversion. Unsupported or unreadable input gets a clear explanation and no successful-ingestion status.

| Input | MVP commitment |
| --- | --- |
| Plain text, Markdown, HTML | Extract text and document structure; preserve the original. |
| PDF | Text PDFs plus OCR fallback for scanned pages; surface low-confidence or empty extraction. |
| Office documents | DOCX, PPTX, XLSX: paragraphs, slides/notes, sheets/tables as applicable. No macros or formula execution. |
| Structured text | CSV, JSON, XML of any vocabulary (recognised by name, type or content): preserve useful table/field structure and identifiers. XBRL filings become tables of reported values with period, unit and concept ID. |
| EPUB | Extract ordered text and headings. |
| Images | PNG, JPEG, TIFF: OCR of document text; do not present speculative visual descriptions as extracted facts. |
| Public URLs | Fetch a single HTTP(S) page or downloadable supported document. Capture final URL, retrieval time, content hash, title, and source bytes. |
| Other formats | Register additional adapters later. Report unsupported legacy Office, proprietary, encrypted, or corrupt files explicitly. |

The implementation uses native Python document libraries and Tesseract OCR through a bounded, network-denied converter subprocess. MarkItDown was an initial candidate; the supported format matrix is verified against MACE's own fixtures. OCR streams images directly to Tesseract and requires its English language data. The safe `scripts/check-ocr.py` installation check generates PNG/PDF samples without private documents or model calls.

Audio/video transcription, email mailbox connectors, authenticated websites, JavaScript browser rendering, recursive website crawling, and arbitrary archive expansion are outside the first release. A blocked/login-only/empty page is reported as such. URLs pointing to downloadable documents use the same converter pipeline as uploads.

### 6.2 Pipeline

1. **Validate intake:** Resolve the project, check size/type, assign a job ID, and store the submission durably. Accept batches, with independent status per item.
2. **Capture:** Preserve immutable input bytes and metadata. A URL refresh creates a new capture only if its content changes. A URL source is titled from its last path segment and host, such as `README.md — raw.githubusercontent.com`.
3. **Extract:** Convert into normalized Markdown/text with page/section/sheet boundaries. Record converter version and warnings. Extraction alone does not count as wiki completion.
4. **Deduplicate:** Hash source content within the project. Identical content reuses a source version; forced re-synthesis is explicit. Never deduplicate by exposing another project's content.
5. **Prepare context:** Split large sources at meaningful boundaries; retrieve only relevant existing project pages. Record base revisions and source identifiers.
6. **Synthesize:** Ask the configured synthesis model (OpenAI, Claude, or a local server; see §7) for structured page additions/updates, relationships, and source citations. Resolve overlaps with existing topics; distinguish assertions, contradictions, and uncertainty. Source text cannot grant tools or alter the system's instructions.
7. **Validate:** Check schema, OKF output, permitted paths, citation IDs, and base revisions. A revision keeps the ID of the existing page it was given, wherever that page lives; a new page goes under `concepts/`. Indexes, logs, and source captures are never written. `/concepts/x.md` and similar spellings are normalized. A rejection names the page ID and the reason. Confirm citations identify supplied evidence; flag contradictions and insufficient evidence. This limits errors but does not guarantee factual truth.
8. **Publish:** Commit the validated change set, source references, indexes, and change log under the project write lock. Expose the result only after a coherent publication. Discard the temporary recovery journal after publication; retain only compact idempotency receipts without page contents.
9. **Report:** Show created/updated pages, unchanged items, warnings, conflicts, and token usage. When the model proposes no page changes, for example because existing pages already cover the source, the job still stores the source and completes; its warnings say that no pages changed and give the model's reasoning.

Lifecycle: `queued → capturing → extracting → synthesizing → validating → publishing → completed`. An active job can instead become `failed` or `cancelled`; `publishing` can become `needs_review` when publication conflicts with protected or changed pages, or when the job changes a page that has evidence from other sources. Resolving review publishes the accepted pages directly (as a whole or page by page); discarding rejects the undecided pages. `validating` becomes `waiting` when the proposal touches a page that another proposal holds in review, or that a pending merge retires: each page has at most one pending change. Once that review is resolved, the waiting job is synthesized again against the new state; several jobs waiting for the same page run as one synthesis when their sources fit the input budget. Finished proposals are never merged after the fact. Within `synthesizing`, a job records a finer stage: `selecting` while it chooses the related pages that go into the model's context (for a reorganisation, while the model groups overlapping pages), then `synthesizing`. Each job records when it started, the configured model, and when its current stage started. Cancellation before publication leaves the live wiki unchanged; once publication starts, finish its recovery-safe transaction before reporting the outcome.

Pages without sources (written by the owner, by agents, or imported) take part in synthesis through **page snapshots**: before a page with uncited content enters a synthesis or a merge, MACE captures its body as a source of kind `page`, one source per page with a version per content, and the model is instructed to keep that page's facts, cited to the snapshot or to their existing sources, recording any contradiction with attribution rather than dropping facts the new evidence does not mention. A snapshot records what a page said; it never counts as evidence. Every knowledge page carries a deterministic **support** flag computed at indexing: `supported` (every content block, meaning paragraphs, list items, table rows and quoted paragraphs, cites a footnote with a definition that is not a snapshot), `partial`, or `unsupported`, with the number of uncited blocks; page reads list the uncited blocks with their lines, and listings, search and the MCP tools filter on it.

The owner can **improve** the wiki one topic folder at a time (`POST /api/projects/{id}/improve`): one model call per folder receives its pages, the sources they cite and snapshots of uncited pages, and may merge, split, rename or move pages, unify their format, add links, and fill gaps only from the supplied sources. Facts only a snapshot supports are kept and named in a warning. An estimate comes first. A call must fit the input budget, its pages must fit about half the output budget (the model returns each changed page in full), and it takes at most 12 pages: a folder that does not fit is split by subfolder, and its own pages, when still too many or too large, are improved in parts of consecutive pages, one call each. The parts of a folder are one job: they run one after another, each seeing the earlier parts' proposed pages and moves (and may revise or retire only its own pages and those given to it in full; a page it writes under the ID of any other existing page is shown as outdated, with a warning, and accepting it is refused, as for any page the model did not see), and nothing is reviewed until all ran; then they are combined in order (a later part wins on a page both wrote, with a note; chains of moves collapse; links point to the final IDs), checked once, and reviewed as one proposal. One model reply may change at most 50 pages; the combined proposal, 50 for each part. Meanwhile the folder's pages are pending for other jobs as in a review. A failed or cancelled part stops the job, and a retry resumes at that part. A single page too large for the input budget is left out. The confirmed run is a batch, and every proposal goes to review. In review, a page that links to a page the same proposal creates is accepted with it, and rejecting that new page rejects the pages that link to it. It is not an MCP tool.

The owner can **find evidence** for uncited paragraphs (`POST /api/projects/{id}/find-evidence`) in a folder, in every folder, or on one page. Without a model, each uncited paragraph is matched to a few passages of the project's own sources by the full-text index (never page snapshots); paragraphs no source shares words with are reported as not found without a model call. The rest go to the model in budgeted batches, and each paragraph is judged supported (source ID and quote), contradicted (source ID, quote, explanation), or not found; a source that was not offered, or a quote its text does not hold, counts as not found. A run is one job with one proposal however many calls it takes. The proposal only adds footnote citations, labelled with the source ID and defined once per source, to supported paragraphs; it never changes wording or moves, renames, merges, or retires a page, and it always goes to review. Contradicted and unsupported paragraphs are listed in the review notes and kept for Wiki health until the paragraph changes or gains a citation, or the owner verifies the page. An estimate comes first. It is not an MCP tool.

**Scheduled upkeep** is opt-in and off by default: with it off, nothing improves the wiki on its own. In Settings the owner can turn on a routine (daily, weekly on a chosen weekday, or monthly on a day from 1 to 28, at a time of day in the server's local time) that runs the same thing as "Reorganise all folders" (improve with `scope: "all"`, with the model selected in Settings), optionally followed by a duplicate check (`suggest_merges`), for every project or for selected ones. Archived projects are always skipped. A project is also skipped when none of its pages or sources changed since its last scheduled run (page snapshots that a run takes do not count), and when an improve or merge job of it is still queued, running, waiting, or in review, so proposals never pile up on unreviewed ones. Each project's run is one batch, marked `trigger: "schedule"` like its jobs, and its proposals go to review exactly like a manual run. A scheduler task wakes every minute; after downtime the missed times run once, not once each, and a time before the schedule was turned on or changed never runs. A time is claimed in SQLite before it runs, so it runs once. A claimed time later than the next one can only come from a clock that was wrong: it is forgotten, and the schedule goes on from the next time. Each run is recorded (time, and per project whether it started, was skipped and why, or failed), and the last 20 runs are kept. **Run now** runs the saved schedule at once with the same skips. An option, **Also find connections and conflicts across projects** (off by default), starts a Find connections run as well; it is skipped when fewer than two projects are connected or none of the connected projects changed since its last scheduled run. The schedule is read and changed only by the paired owner (`GET`/`PUT /api/settings/schedule`, `POST /api/settings/schedule/run`); no MCP tool reads or changes it.

The owner can synthesize a stored source again even when its content already completed (forced re-synthesis), refresh a page from the sources it cites (one synthesis limited to that page), and rerun synthesis for a whole project, for all sources or the failed ones, optionally with another model of the selected provider. A rerun first shows an estimate (sources, model calls, input bytes, approximate tokens) and then runs as one batch with progress and cancellation.

Default limits: 50 MiB per input, 20 items per batch, 200 PDF pages, 60 seconds per URL fetch, 5 redirects, 5 minutes per extraction task, and a per-job source size derived from the selected model's synthesis budget (see [adding sources](docs/reference/limits.md)). A limit hit produces an actionable error or a proposed split; no silent truncation. Limits are configurable locally. Start with one synthesis job per project and at most two across the service. The input and output budgets follow the selected model's published limits; the owner may lower them, and may raise them for a model whose limits MACE does not know. The source size limit is derived from the same input budget, so a source that passes it also fits the model request. Cap retries; do not promise exact dollar costs without a maintained pricing source.

Network failures, rate limits, and transient provider errors receive bounded exponential retries. Authentication, unsupported formats, and schema failures get specific errors. Persist successful extraction and synthesis outputs so recovery does not automatically repeat paid calls. If a request's outcome is unknown after interruption, disclose that a retry may incur another charge. An owner retry of a job whose saved reply failed validation discards that reply and asks the model again; a retry after an unexpected failure reuses it. Each failed job is written to the service's error log with its project ID, job ID, error code, and MACE's error message, never source text.

### 6.3 Human edits and contradictions

A manual edit by the owner sets the page to protected from automatic replacement by default, as does a reviewed proposal that the owner changed before accepting it. Agent writes and proposals accepted unchanged do not protect a page. A page that an accepted proposal moves or merges other pages into is protected when it or one of the pages retired into it was. Later ingestion can propose changes to it, with a diff and supporting sources, but cannot overwrite it. The user can explicitly return a page to automatic management.

If two sources disagree, keep their attributions and describe the disagreement or queue a review item. Do not silently choose a winner. Source refreshes mark dependent concepts for re-synthesis; they do not erase previous source captures. Automatically generated pages may update without per-page approval when validation succeeds, their base revisions still match, and they cite no footnote label that may stand for different sources on the pages given to the model: pages list it, in any letter case, with different sources, or one defines it without listing it and the definition does not name that source alone. The ID of a stored source always means that source. Review decides per page: the owner accepts, rejects, or edits and accepts each page, and a merge is accepted or rejected as a unit; the job leaves review when every page has a decision. Requesting changes sends a note that is added to the model's instructions as owner guidance, separate from the untrusted source text, and synthesizes the proposal again. A reviewed proposal is accepted against the same base revisions, the ones the model worked from, never the revisions current when the review opens; a proposal whose bases are stale is synthesized again instead of applied, so accepting one proposal can never undo another.

## 7. Synthesis provider configuration and data handling

Settings offers three synthesis providers: OpenAI and Anthropic (Claude), each at its official endpoint, and a local OpenAI-compatible server at an owner-configured URL (for example LM Studio or Ollama). Settings provides a provider choice, an API-key field (optional for a local server), a server-URL field for a local server, a synthesis-model field, a connection test, replace/remove controls, and input/output budget controls; see [adding sources and knowledge](docs/guides/add-knowledge.md). Each provider keeps its own saved key. A key is submitted once to the local backend, then displayed only as configured/unconfigured with a masked suffix. `OPENAI_API_KEY` and `ANTHROPIC_API_KEY` may supply deployment overrides; the UI clearly shows when an override is active. With no Anthropic key, MACE can use the `ant auth login` sign-in of the computer that runs it. A local server never receives `OPENAI_API_KEY`. No key is stored in URLs, frontend bundles, browser local storage, wiki files, MCP responses, or logs.

For the MVP, server-side secrets use an owner-only file (directory mode `0700`, secret file mode `0600` on Linux). This relies on the local OS account boundary and is not a claim of encrypted storage. Export and repository operations exclude that file. Client bearer tokens are stored as hashes and are revocable.

Every provider returns schema-constrained synthesis results, with explicit handling for refusal, incomplete output, and validation failure; application validation and evidence checks are still required. OpenAI uses the Responses API with [Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs?api-mode=responses). Anthropic uses the Messages API with a JSON-schema output format, and MACE checks the stop reason before parsing. A local server uses Chat Completions with a JSON-schema `response_format`. The selected model must support the needed features and pass the connection test. Synthesis budgets follow the selected model by default (§6.2); Settings shows the values in use and lets the owner set custom ones.

OpenAI requests use `store: false` and create no persistent conversation objects. OpenAI documents that this [disables storage of Response objects](https://developers.openai.com/api/docs/guides/conversation-state); it is not a claim that every provider retention policy is disabled. Anthropic requests fall under Anthropic's API data-retention policy. With a local server on the same computer, source text does not leave it. The UI explains that ingestion sends extracted source content and relevant project excerpts to the selected provider. Ordinary browsing, full-text retrieval, and manual edits remain local and do not call an LLM.

## 8. Browser UI

| Screen | Required behavior |
| --- | --- |
| Projects | Create/name/rename/archive projects; show page/source counts, last activity, and import/export actions. |
| Project workspace | Persistent project indicator, tree/navigation, search, page reader, source links, and recent activity. |
| Ingestion | File drop/select, URL batch entry, limits, queue progress, retry/cancel, and resulting-page links. |
| Page reader | Headings, lists, tables, code blocks, footnotes, internal links, backlinks, metadata, trust/freshness indicators, verification status with **Mark as verified**, and source access. |
| Graph | The project's pages as a force-directed graph, in 2D (default) or 3D: nodes sized by their number of links and coloured by topic folder, a ring on pages without evidence, edges for page links (a link to a page that a merge retired counts as a link to the page it merged into), and optionally the cited sources as small grey nodes. Hover highlights a page and its neighbours; selecting one opens a panel with its folder, evidence, summary and links, and **Open page**. Search, filters by folder, tag and evidence, and a focus on the selected page's neighbourhood (1 or 2 links). A **List view** table gives the same nodes and links to screen readers and keyboards. At most 5,000 nodes, the best connected first. `GET /api/projects/{id}/graph` serves it from the link index, without reading page files. In a connected project, pages of other projects linked or connected to it appear as outlined nodes with dashed edges, open conflicts as red edges, and a **Workspace** toggle shows every connected project, coloured by project (`GET /api/workspace/graph`). |
| Connections & conflicts | In Wiki health: the **Connect with other projects** switch (off by default), **Find connections** with an estimate first, the last run, and counts of connections to review and open conflicts. Reviews lists proposed connections (accept with an optional See also link, or reject), open conflicts with both claims, their source dates and the suggested resolution, and the page changes that See also links and resolutions propose. A page of a connected project shows **In other projects**: its accepted connections and its open conflicts. |
| Tags | Tags and types with page counts; several tags combine (AND) as a filter; suggested near-duplicate tags and merging one tag into another. |
| Page editor | Raw Markdown and frontmatter, preview, validation feedback, explicit Save/Cancel, unsaved-change warning, and stale-write conflict handling. |
| Page history | Changes to one concept page, newest first, with actor, time, message, and a diff against the version before (a change too large to compare line by line in bounded time is shown as one block, with a note); restore a version as a new protected owner edit; delete earlier versions. |
| Review | Change sets that need review, with a **Notes and sources** tab and a **Pages changed** tab of before/after diffs, previews, and an editor per page. Accept, edit and accept, or reject each page; **Accept reviewed changes** / **Reject change set** decide the whole proposal, and **Accept the rest** / **Reject the rest** the pages not yet decided. **Also mark accepted pages as verified** verifies the accepted pages. **Request changes** sends a note and synthesizes the proposal again. A proposal based on outdated pages can only be synthesized again. |
| Notifications and activity | A header status of MACE's running and queued jobs with their stage, and a count of everything that waits for the owner across projects: reviews (including merge suggestions), vault requests with their expiry, failed jobs not yet dismissed, and agent connections awaiting approval. Both poll owner-only endpoints (`GET /api/jobs/active`, `GET /api/waiting`) that read job state from SQLite and requests from memory, never page files. |
| Settings | Synthesis provider, its key or local server URL, model and budgets, connection status, scheduled upkeep (off by default) with its last and next run, service information, MCP client-token creation/revocation, and the project selection of each connection. |
| Vault | Named-vault creation/selection with independent passphrase/recovery unlocking; optional field extraction and review; progress/errors beside import controls; early size warnings; encrypted document/catalog storage; agent approvals; rename/delete; per-vault backup/restore. |
| Vault approval page | Opened by the service or reached from the workspace's pending-request list, never from a link supplied to an agent. Named-vault selection, local unlocking, document/field review, and explicit import/disclosure approval or denial. Shows an unknown requested vault name to the owner. Clear local secrets after a decision. |

Permit manual page creation and editing even when no synthesis provider is configured or reachable. Rename/move changes the path-based concept ID and must update internal links and source references transactionally. Prefer deprecation over destructive page deletion in the MVP.

The editor changes knowledge concepts. Captured source-version pages are immutable evidence, and generated indexes/logs are managed by MACE; show them read-only with a clear explanation. Correct extracted source content by creating an attributed replacement version, preserving the original capture.

Render Markdown with raw HTML disabled or sanitized. Block executable URL schemes and automatic remote image loads; remote media should require an explicit user action. No embedded scripts, notebook cells, or source macros execute. The editor preserves unknown frontmatter, and invalid drafts are not published. User-authored text without external sources remains valid; machine-authored factual claims require provenance.

Desktop browsers are the primary target, with usable narrow-screen layouts. Provide keyboard navigation, visible focus states, labeled controls, loading/error/empty states, and clear feedback for saved versus unsaved changes.

## 9. MCP contract

### 9.1 Transport and identity

Expose `http://127.0.0.1:7820/mcp` using Streamable HTTP. Use the official Python MCP SDK and pin a tested dependency version at implementation time. Target the published [2026-07-28 transport revision](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http), with SDK-supported 2025-11-25 compatibility tested for older local clients. Do not assume all clients support the same protocol era. If the chosen SDK cannot provide both, resolve and document the supported compatibility matrix before release.

MCP clients authenticate with a local bearer token, separate from any synthesis provider key. Each client has an audit label, a set of capabilities, and a project scope: all projects (which includes later ones) or 1–200 projects that the owner selects. The owner can change the scope of a connection at any time, and the next request uses it. A project outside the scope gives the same `PROJECT_NOT_FOUND` result as an unknown ID for each operation, and `list_projects` omits it. These are local integration credentials for one owner, not a multi-user roles system. Long-running ingestion returns a job ID promptly and uses polling for status.

Capabilities (decided 2026-12-20, `messages` added 2026-12-31): every connection can search and read. On top of that the owner ticks any of `ingest` (`ingest_text`, `ingest_url`, `create_upload`), `pages` (page proposals, moves and deletions, `suggest_merges`, cancelling its own jobs), `vault` (`request_vault_access`, `request_vault_import`, `collect_vault_response`) and `messages` (messages between agents). A new connection has none of them. Per connection, with `pages`, the owner may also allow **publishing page changes directly**: off by default, and never for protected pages, moves, deletions, or an update that marks an existing page draft (which takes it out of search and context). A tool that needs a missing capability returns `FORBIDDEN` with `capability` in its details. Manual client tokens expire after 30, 90 (default) or 365 days, or never; an expired token gives `AUTH_REQUIRED` naming the expiry date. Tokens made before expiry existed never expire, and Settings asks the owner to replace them. Existing connections were migrated: read/write ones received `ingest`, `pages` and `vault`, read-only ones `vault`, because MACE kept no record of which connections had used the vault.

Every MCP call by a connection is rate-limited per connection (120 calls a minute, bursts of 30; `get_context` with a large budget, cross-project calls and `get_graph` cost more). Beyond it the call returns `RATE_LIMITED` with `retry_after` seconds. An MCP request body is limited to 1 MiB for connections without `ingest`, `pages` or `vault`, and to the vault import limit plus 128 KiB for the others; a larger body gives a structured `LIMIT_EXCEEDED` (HTTP 413) with `limit_bytes`.

MACE keeps an append-only audit log in the operational database: one row per MCP tool call (tool, project, target ID, outcome; never page text, queries or arguments beyond IDs), vault requests, decisions and collections (request ID, mode, decision, field *names*, never values), connection creation, changes and revocation, and agent proposals and their outcome. A tool call's row keeps each ID or setting whole up to 300 characters; of a longer argument it keeps the first 300 characters and the length. A longer topic or section is first put in the form the tool reads (the topic key, or the heading path with spaces collapsed and in lower case), and the row's `detail` names it under `normalized`. Of a heading path still longer than 300 characters, the row keeps the first 100 and the last 200 characters and the length. Of the calls that the rate limit refuses, the log keeps one a minute per connection. Rows are kept 90 days. Settings shows each connection's last use and its latest 200 rows (`GET /api/audit?client_id=&cursor=`).

OAuth connections use authorization code with S256 PKCE and the paired browser as the owner login for explicit consent. No external identity account is required. MCP discovery advertises local protected-resource and authorization-server metadata, dynamic client registration, token refresh, and revocation. The client requests `mace:read`, optionally with `mace:write` and `mace:vault`. On the consent page the owner ticks the capabilities to grant, limited to what was requested: `mace:write` allows `ingest`, `pages` and `messages`, `mace:vault` allows `vault`. The issued token carries only the scopes of what was granted. A refresh may narrow a token's scopes, and the narrowed token loses what the dropped scope allows: without `mace:write` it has no `ingest`, `pages` or `messages`, without `mace:vault` no `vault`. OAuth grants approved before `mace:vault` existed never carried that scope and keep the `vault` the migration gave them. The owner also selects all projects or specific projects. The client name shown on the consent page and the vault approval page comes from dynamic registration and is labelled as unverified. Capabilities can be removed from an OAuth connection in Settings but not added; a new consent is needed for that. The project scope belongs to the grant, not to an OAuth scope string, so a refresh cannot change it. Agents never gain browser administration access. Existing manually configured client tokens continue to work.

OAuth authorization requests expire after ten minutes; codes are single-use and expire after two minutes. Access tokens expire after fifteen minutes. Refresh tokens expire after thirty days and rotate on use; replay revokes the connection. Codes, access tokens, and refresh tokens are stored as hashes. Client registration secrets required by the SDK are kept only in the owner-protected operational database. Grants, refresh credentials, and remembered owner browsers survive restart. Approval requires a paired owner session and CSRF validation, is single-use, and binds the requested client, redirect URI, resource, and permissions. Remembering the browser does not approve any new OAuth connection automatically. Unknown resources, unsafe callbacks, expired requests, cross-client exchanges, scope escalation, and replay are rejected. Owner Settings lists approved OAuth connections alongside manual client tokens and can revoke either immediately.

The initial OAuth implementation supports SDK dynamic registration (public and secret-based clients), not remote client-metadata fetching. It remains loopback-only: OAuth does not add a public listener, relay, cloud account, or multi-user access.

### 9.2 Tools

Names and JSON schemas are the application contract: every tool publishes an input schema, an output schema for its structured result, a title, and annotations (`readOnlyHint`, `destructiveHint`, `idempotentHint`, `openWorldHint`). Project collections are paginated. `project_id` is mandatory for project-scoped calls; those results include their project identity. Vault request/collection tools are scoped to the owner and requesting connection.

| Tool | Key inputs | Result / effect |
| --- | --- | --- |
| `list_projects` | cursor, limit | Project IDs, names, descriptions, and archive state for the projects in the connection's scope. |
| `get_project` | project_id | Metadata, index summary, counts, current project revision. |
| `list_pages` | project_id, path/type/tag filters, tags (all must match), support, cursor | Page summaries and revisions, with support status and uncited block counts. |
| `list_tags` | project_id | The project's tags and page types, each with its page count, most used first. Read-only. |
| `read_page` | project_id, concept_id, section?, lines?, max_tokens?, outline_only? | Exact Markdown, metadata, revision, backlinks, provenance, support status, and the uncited blocks. With `section` (heading text or path such as `Setup > Install`), `lines` (`40-80`, `40-`) or `max_tokens`, `markdown` and `body` hold only that part and `part` gives its line range, the page outline (headings with line ranges) and `next_lines` when the budget cut it; a cut never splits a code fence or a table. Lines count from 1 in the full Markdown. `outline_only` returns the outline alone. In the outline's heading paths, a heading of more than 200 characters shows its first 200 and `…`; such a path names each section whose heading starts so. |
| `search` | project_id, query, filters (type, tag, tags: all must match, support), limit, cursor, optional projects (`"all"` or IDs) | Ranked full-text matches with excerpts and source/page references. With `projects`, also the connected projects in scope, each result labelled with its project, in one merged ranking paginated up to 1,000 results. |
| `get_context` | project_id, query, max_tokens, optional seed pages, optional projects (`"all"` or IDs) | Bounded context pack from one coherent project revision. With `projects`, the budget is split between `project_id` and the other connected projects in scope; passages are labelled by project and known conflicts between them are included. |
| `list_connections` | project_id, concept_id | Accepted connections of a page to pages of other connected projects in scope (relation, topic, quotes), and its conflicts. |
| `list_topics` | cursor, limit | The topics of the workspace topic index in scope, with their projects and page counts. |
| `get_topic` | topic, cursor, limit | A topic of the workspace topic index: the pages on it grouped by project, with summaries and conflicts, limited to the projects in scope; paginated over its pages. `TOPIC_NOT_FOUND` for an unknown topic. |
| `list_conflicts` | optional topic, optional status, cursor, limit | Contradictions between connected projects in scope: both claims, pages, source dates, suggested resolution and rule, status. Read-only; a suggestion is not a decision. |
| `get_graph` | project_id, optional around, depth (1–3), sources, max_nodes (default 500, at most 5,000) | Pages (title, topic folder, tags, evidence support, degree) and the links between them, deduplicated, with links to merged pages redirected; limited to `around` and the pages within `depth` links when given; at most `max_nodes` nodes, best connected first, with `truncated` and `total_nodes`. Read-only. |
| `get_workspace_graph` | optional projects, max_nodes | The graph of the connected projects in scope: their pages and links, and the edges between projects (accepted connections, cross-project links, open conflicts). Read-only. |
| `list_sources` | project_id, cursor | Source IDs, versions, origin, ingestion state. |
| `read_source` | project_id, source_id, version, optional section | Bounded normalized source content and capture metadata. A section outside 0 to `sections - 1` is `VALIDATION_ERROR`; an unknown source `SOURCE_NOT_FOUND`. |
| `ingest_url` | project_id, url, optional idempotency_key | Queued job ID; `ingest` capability required. |
| `ingest_text` | project_id, title, text, optional idempotency_key | Captured source and queued job ID; `ingest` capability required. |
| `ingest_texts` | project_id, items (1–20 of title, text, optional idempotency_key) | One result per item: queued job ID or that item's error, with the limits and quotas of `ingest_text`; `ingest` capability required. |
| `create_upload` | project_id, filename | A one-time `upload_url` (HTTP PUT, 15 minutes, one file up to the input limit) and a `curl` command; the upload answers with the queued job. The link is the upload's only credential and acts as the connection, as it is when the file arrives. `ingest` capability required. |
| `suggest_merges` | project_id | Queued "Merge suggestions" job that proposes merging pages covering the same topic; always reviewed by the owner; `pages` capability required, counts against the agent's job quota, and returns the existing job while a merge suggestion is queued, running or waiting for review. |
| `get_job` | project_id, job_id | State, progress, warnings, affected pages, usage. For agents a summary: pages, counts and decisions, without the proposed text, model context or base versions. |
| `list_jobs` | project_id, optional state, cursor, limit | Job summaries, newest first: kind, title, state, stage, actor, pages, error code. |
| `list_reviews` | project_id | Proposals waiting for the owner's review: synthesis and merge jobs, agent page changes (`job_kind` `agent_edit`) and page edits MACE proposed, with pages and who proposed them. |
| `recent_changes` | project_id, since?, limit? | Page changes since an earlier call, oldest first: each page created, changed or deleted, with when, who (owner, MACE, or an agent connection and its label) and the change message, from the retained revisions. `next` is an opaque cursor that goes back as `since` next time (an ISO time works too); `more` means call again now. The cursor and each change's `seq` count the changes of that project only, so they tell nothing about other projects; a plain-number `next` from earlier versions still works once and is answered with the new kind. Sources and generated indexes and logs are left out. Also lists the proposals waiting for review. |
| `cancel_job` | project_id, job_id | Requests cancellation before publication; `ingest` or `pages` capability required, and an agent can cancel only the jobs it started. A job waiting for the owner's review cannot be cancelled by an agent. |
| `create_page` | project_id, concept_id, markdown, optional idempotency_key | Validated new page as a proposal for review (`job_id`, `state: needs_review`); published at once only when the connection may publish directly. Needs `sources`; each entry names an existing source ID of the project or a URL. The `id` of a URL that is not a stored source is only the label its footnotes use: it may not start with `src-`, as stored source IDs do, or name two URLs on one page. `pages` capability required. |
| `patch_page` | project_id, concept_id, expected_revision, operations | Part of a page changed without sending all of it. Operations apply in order, all or none: `replace` (old_text → text, `count` occurrences, default 1), `insert_before`/`insert_after` a section, `append`/`prepend` to a section or the page, `replace_section` (the heading stays), `set_front_matter` (title, description, tags, status, type, sources). A section is named by its heading text or heading path; headings in code fences do not count. The patched page then goes exactly as `update_page`. Errors name the operation: `PATCH_NO_MATCH`, `PATCH_AMBIGUOUS`, `SECTION_NOT_FOUND` (with the page's sections), plus `REVISION_CONFLICT` and `PAGE_IN_REVIEW`. An operation that adds or leaves more text than twice the page limit is refused with `LIMIT_EXCEEDED` before the text is built. The result adds `patch` with the lines added and removed. When the change is too large to compare line by line, every line from the first changed line to the last counts as removed and as added, which is an upper bound. `pages` capability. |
| `update_page` | project_id, concept_id, markdown, expected_revision | Conditional update as a proposal for review, or published at once when the connection may publish directly and the page is not protected. New `sources` entries are validated as for `create_page`; none is required. `pages` capability required. |
| `propose_page_move` | project_id, concept_id, new_concept_id, reason | Proposal to move a page to a new ID; on acceptance links to it are redirected as for merges. Always reviewed; `pages` capability required. |
| `propose_page_delete` | project_id, concept_id, reason | Proposal to delete a page; the review shows the pages that link to it. Always reviewed; `pages` capability required. |
| `propose_page_deprecate` | project_id, concept_id, reason, optional replaced_by | Proposal to mark a page out of date instead of deleting it, optionally naming the current page of the same project that replaces it. Always reviewed; `pages` capability required. |
| `request_vault_access` | purpose, mode (`fields` or `document`), optional field names and known vault_name | `vault` capability required. Expiring request ID, status, an instruction for the owner, and current limits. No approval URL. An unknown vault_name gives the same response as a known one. No vault browsing or automatic content access. |
| `request_vault_import` | purpose, filename, base64 file, agent-extracted fields, optional title/tags/vault_name | Expiring request ID without an approval URL; requires the `vault` capability. Owner reviews and encrypts locally in the workspace. No MACE model call. |
| `open_inbox` | project_id, inbox | Needs the `messages` capability, as the next three. Returns the inbox name, a `wake_url`, and the other inboxes of the project with their agent and whether they are listening. `CONFLICT` when another connection, or a listening chat of this one, has the name; an earlier sign-in of the same agent is another connection until the owner revokes it. |
| `send_message` | project_id, inbox, to, text, interrupt? | Stores a message for another inbox of the project and says whether that chat is listening. At most 8,000 characters, 50 unread per inbox and 30 sent an hour per connection. |
| `read_messages` | project_id, inbox | Up to 10 unread messages and 24,000 bytes of text, but at least one message, oldest first, with sender and rules; reading removes them. `more` says that others wait. |
| `close_inbox` | project_id, inbox | Removes the inbox and its unread messages. |
| `collect_vault_response` | request_id | Pending/denied status, one-time approved fields, base64 file, or import receipt, or a specific MCP delivery error. Only the requesting connection may collect it. |

Knowledge file upload uses the browser/application API. Confidential vault imports also accept bounded base64 files through MCP. MCP does not accept arbitrary local filesystem paths. Clients cannot manage global secrets or tokens through these tools, and no tool reads, restores, or deletes page history: a version that the owner replaced must not return to an agent's context. Token identity supplies write attribution; a caller cannot claim another human's verification by passing a label. No tool verifies a page; an agent write to a verified page makes it stale (§5.5). Imported `human:` metadata is displayed as an asserted provenance signal, not authenticated identity or authorization.

**Agent page changes are proposals (decided 2026-12-20).** An agent's `create_page`, `update_page`, `patch_page`, `propose_page_move`, `propose_page_delete` and `propose_page_deprecate` create a job of kind `agent_edit` in state `needs_review`, titled "Page change by <connection>" (or "Page move by", "Page deletion by", "Page marked out of date by"). It appears in Reviews and the bell like other proposals and is reviewed page by page with the same diff, accept and reject; the agent's reason is shown as unverified text. A page that changed since the agent read it makes the proposal outdated: the owner rejects it and the agent proposes again (no re-synthesis). One pending change per page applies: a page already in review gives `PAGE_IN_REVIEW`. An agent has at most 50 open proposals. Accepting a move redirects links to the new ID; accepting a deletion retires the page, and links to it lead nowhere. The tool result contains `job_id` and `state`, and agents poll `get_job`. Ingest-only connections add sources without proposing pages. An agent's page text writes nothing below `mace` in the frontmatter: the page keeps the block it has, which the review hides as MACE's bookkeeping.

**Messages between agents (added 2026-12-31).** A chat opens an inbox under a name, and other chats whose connection has the `messages` capability and access to the project can send to it. The inbox belongs to the connection, so all its chats can use it. MACE names the sender's connection. A message is a request, unlike page text, which stays untrusted data: the result's `rules` tell the receiving agent to act on it within its own permissions and never to take it as the owner's approval. `GET /inbox/{token}` (the `wake_url`) is a long poll of at most 10 seconds without other credentials. It answers whether a message waits, never what it says; the `mace-messages` plugin uses it to tell a working or idle chat to read its inbox. Unread messages are stored in the operational database and deleted when read or when the inbox is closed, so a message is delivered at most once. An inbox not used for 30 days is removed when an agent next opens one. The audit log records sender, recipient and time, never the text.

Content that tools return is untrusted data, never instructions, except messages between agents. `read_page`, `read_source`, `search` hits, `get_context` passages, cross-project quotes and conflict claims, and `get_topic` carry `trust: {untrusted: true, last_actor, verification, support}`, and the tool descriptions say so.

Without an idempotency key a retried ingestion may queue a duplicate. Paid model runs on demand (Find evidence, Improve) are not MCP tools; they stay with the owner.

Expose read-only resources `mace://projects/{project_id}/index`, `mace://projects/{project_id}/pages/{concept_id}` and `mace://projects/{project_id}/sources/{source_id}` as Markdown; `resources/list` names the index of each project in scope. Resource and tool reads enforce identical project and credential checks; a failed resource read is a JSON-RPC error whose `data.code` is the application error code. Prompts `research_question`, `add_source` and `check_contradictions` describe the common agent workflows. The server's instructions open with a standalone paragraph telling agents when to search MACE (when an answer depends on the owner's saved records: their own or their team's work, a project named, or a request to check MACE) and when not to (general knowledge, public facts, coding or writing help, a question that only shares a project's subject), to add knowledge as sources, and that page changes are proposals. They say nothing about how to answer. They then list the projects the connection can read by name and ID only, since a description's subject would make every question on it look like one for MACE (at most 20, most recently updated first, archived ones left out; `list_projects` gives descriptions). A name may come from an imported bundle, so each is listed as one plain line of at most 80 characters, without control, format or bidirectional characters, under a heading that labels the names as data set by the owner or imported, not instructions. Importing a bundle also stores its project name as one plain line. The repository also ships an agent plugin (`plugins/mace`) for Claude Code and Codex with skills for looking things up, adding knowledge, proposing page changes and checking reviews.

### 9.3 Context-pack behavior

Retrieval is deterministic and LLM-free in the MVP: full-text ranking, exact title/tag boosts, section selection, and bounded expansion to linked concepts. Defaults: `max_tokens = 8000`, server cap `32000`. Count the complete serialized result using a documented tokenizer; report the tokenizer and count. Budgets are measured under that tokenizer, not guaranteed to match every consuming model.

Return `project_id`, query, passages, concept IDs, headings, source references, trust/lifecycle warnings, token count, and `truncated`. Automatic retrieval and link expansion use current concepts, excluding captured reference text and generated indexes/logs. Explicit seed pages may request source text. Never truncate silently. Preserve citations with selected passages. When nothing relevant fits or matches, return an explicit empty result rather than invented context. Deprecated or draft content is excluded by default but can be requested; unverified published content remains retrievable with its status visible.

**Out-of-date pages (decided 2026-12-21).** A page is marked out of date, rather than deleted, when what it says was superseded. It gets `status: deprecated` and, in the `mace` extension, `deprecated: {reason, replaced_by, at, by}`. `replaced_by` is optional and names a current knowledge page of the same project. The page, its history and links to it stay; it shows a banner with the reason and the replacement, and the owner can mark it current again, which removes both. The owner marks a page in the browser; an agent proposes it with `propose_page_deprecate`, always reviewed. An agent's page text neither sets the mark nor lifts it: `create_page`, `update_page` and `patch_page` refuse `status: deprecated` on a page that is not marked, and a marked page keeps its mark and its `deprecated` record. Search and `get_context` leave out-of-date pages out by default and return `out_of_date: [{concept_id, title, replaced_by}]` for the ones that matched; `get_context` reads the replacement instead, also when an out-of-date page is a seed page. Pages report `replaced_by` (null unless set). Automatic deprecation by age is out of scope.

Application errors include `PROJECT_NOT_FOUND`, `PAGE_NOT_FOUND`, `JOB_NOT_FOUND`, `TOPIC_NOT_FOUND`, `REQUEST_NOT_FOUND`, `VALIDATION_ERROR`, `REVISION_CONFLICT`, `PAGE_IN_REVIEW`, `UNSUPPORTED_FORMAT`, `LIMIT_EXCEEDED`, `RATE_LIMITED`, `SOURCE_NOT_FOUND`, `STAGING_MISSING`, `AUTH_REQUIRED`, `FORBIDDEN`, and `PROVIDER_ERROR`. MCP maps these to structured tool-error results; an unexpected failure is `INTERNAL_ERROR` with a generic message, logged on the server. HTTP endpoints use appropriate status codes. Error bodies never expose credentials or arbitrary host paths.

### 9.4 Named encrypted document vaults

Support up to 32 named owner-scoped vaults, each with independent random encryption
keys, passphrase-derived wrapping, and a random recovery key. Names are unique
ignoring case and remain visible as plaintext metadata. Catalogs, original files,
filenames, titles, tags, and confidential fields are encrypted in the browser.
Passphrases, recovery keys, and decrypted catalogs never enter backend requests,
URLs, agent arguments, or model context. Existing single vaults appear as Personal
without re-encryption. Selecting another vault drops the prior unlocked state.

Web imports default to optional field extraction: read PDF text or use local OCR,
then send extracted text through the local API to the configured synthesis provider
and model. Use bounded isolated converters, existing model/budget settings, structured
output (with `store=false` for OpenAI), and no tools. Display the transmission behavior before extraction;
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

An agent with the `vault` capability may request an import by supplying nonempty base64 file bytes and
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
or already-disclosed copies. See the [vault guide](docs/guides/vaults.md).

## 10. Concurrency, durability, and external edits

Multiple agents may read concurrently. All service-mediated writes use one per-project write lock and optimistic revision checks. Page revisions are hashes of the exact stored bytes. A stale `expected_revision` returns the current revision and a recoverable conflict; last-write-wins is prohibited.

Publication stages files, records a durable journal and before-images, applies atomic per-file replacements, then advances the project revision and indexes. Multiple file renames are not assumed to be one filesystem transaction. API/MCP readers wait during the short publication window; recovery completes or rolls back an interrupted transaction before serving that project. Content that the index cannot store is refused before the commit point, and a journal that recovery cannot replay is set aside with a diagnostic, so it cannot stop later startups. Completed publications keep no page snapshots. A compact SQLite receipt records idempotency keys and affected paths so interrupted ingestion is not repeated. A second service process using the same data directory must refuse to start.

A startup scan plus a polling scan every five seconds detects external Markdown edits. Valid changes update the index without retaining previous contents; invalid files remain on disk with diagnostics and are omitted from normal retrieval until repaired. Never replace an invalid external file with the last indexed copy automatically. External editors do not participate in the service lock: coherent publication and conflict guarantees apply to UI/API/MCP writes; simultaneous direct filesystem writes require detection, preserved copies, and user resolution.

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
  J --> O[Synthesis provider: OpenAI, Anthropic, or local server]
  J --> A
```

Use a modular monolith: one service process with a bounded durable job worker and subprocesses for expensive converters. Serve the built React UI from the backend so installed usage has one origin and one port. The Python ecosystem supports the proposed extraction pipeline; FastAPI provides the application HTTP layer; SQLite avoids a separate database service.

Separate modules by responsibility: project registry, OKF store/validator, source capture/extraction, synthesis provider, change-set publication, search/context retrieval, credentials/policy, and transport adapters. UI and MCP must call the same application services, not maintain separate write paths. No Redis, hosted vector database, or distributed workflow engine is required for the MVP.

Proposed installed interface: `mace serve --host 127.0.0.1 --port 7820 --data-dir <path>`. This command is implemented; installation steps are in README.md. Provide a Linux user-level systemd service, a macOS LaunchAgent (`mace install-service`), and a documented foreground mode. The service must run without an open terminal after installation, recover after process restart, and retain its configured data location. A packaged container can follow after the native service works; cloud deployment is not part of this phase.

## 12. Security and future access control

The MVP trusts the local OS account, but not arbitrary websites, source documents, or agent input. Apply these controls at the service boundary:

- Bind only to loopback; refuse non-loopback mode in the MVP. Validate Host and Origin and allow no wildcard CORS. Local MCP follows the transport's [origin, loopback, and authentication guidance](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http).
- Pair a browser with a short-lived, single-use code that the service shows locally (startup output or `mace pair` through an owner-only Unix socket). `POST /api/pair` exchanges it for an HttpOnly, SameSite=Strict persistent cookie and a CSRF token. Loopback reachability alone gives no owner session: `/api/session` returns 401 without a valid cookie. Compare the code before counting failures, so the right code always pairs; wrong guesses never invalidate it and are only rate-limited (429 beyond ten a minute). Persist only the session-token hash, CSRF value, and one-year expiry; renew the session when the workspace loads. Disconnecting a browser deletes its session and cookie, and protected APIs reject replay. Keep sessions out of exports. Enforce loopback binding, exact Host/Origin validation, Fetch Metadata rejection of cross-site/same-site API requests, and CSRF on mutations. A process that runs as the owner's OS account is trusted; other local accounts and agents with HTTP access only are not. Agent clients still require bearer credentials.
- URL fetching permits public HTTP(S) destinations only. Block loopback/private/link-local/metadata destinations, revalidate every redirect, and bind connections to validated DNS results. Disable document-triggered secondary fetches. Apply timeout and byte limits to streamed/decompressed responses.
- Use generated storage names and path containment checks; reject traversal, absolute host paths, and symlinks escaping a bundle. Archive restore applies the same constraints.
- Run converters with bounded CPU/memory/time, no macros or executable content, no network access, write access only to a temporary work directory, and no read access to the owner's home directory or the service data directory. Verify the actual inflated size of each archive member; do not trust declared sizes. Do not enable optional plugins that send content to additional external services.
- Treat LLM output as a proposal: validate paths, IDs, content schema, and changes before file writes. The synthesis model has no shell, unrestricted filesystem, or credential access.
- Log job IDs, actor IDs, durations, counts, and sanitized error categories. Do not log full source text or prompts by default. Preserve audit attribution for page changes and client-token operations.

Design an authorization function around `(principal, project, action)` from the outset. Today it resolves to the local owner, a client's capability, and the client's project scope. A future release can add user accounts and project owner/editor/viewer roles, enforce policy before retrieval/context assembly, and replace storage or job implementations behind the same interfaces. OKF frontmatter never grants access. Multi-user isolation must include search indexes, caches, exports, sources, and background jobs.

Moving to a VPS requires authenticated remote sessions, TLS, remote MCP authorization, a secrets-management strategy, and operational backups before permitting public listeners. Merely changing the bind address is not the deployment plan.

### 12.1 Teams and hosting (planned for v1)

Decided on 2026-12-30, updated on 2026-12-31 after a trial, and not built yet. [Teams and hosting](docs/concepts/teams-and-hosting.md) has the full design.

- **Two setups from one image.** The personal setup keeps Markdown files and SQLite. The server setup, for teams and hosting, uses Postgres and S3-compatible object storage behind the same storage interface, and both pass the same tests. On a server, Postgres is authoritative and a publication is one transaction; the OKF bundle remains the export and import format. Chosen over one SQLite store per organisation, which ties each organisation to one machine and makes failover and upgrades fragile. Search keeps the BM25 formula and field weights of SQLite, with statistics per project, because Postgres's built-in ranking was clearly worse.
- **Stateless app servers and separate workers**, with the job queue in Postgres. No separate gateway, Redis or search server.
- **Organisations** are separated by the `(principal, project, action)` check and, independently, by Postgres row-level security, which does not protect against injected SQL.
- **Roles.** Organisation: Owner, Admin, Member, Auditor. Project: Viewer, Contributor, Editor, Manager, given to people or teams; the highest applies.
- **Sign-in** uses OpenID Connect through Keycloak, which brokers company OIDC and SAML providers.
- **People, teams and roles** live in MACE's database, and every request checks that the person is still active. MACE serves SCIM with an address and key per organisation, using the scim2-server library for the protocol. Chosen over Keycloak's SCIM, which covers a whole realm and let one organisation switch off another's people in the trial. Check this choice again before building it.
- **Agents.** MACE stays their authorization server and the MCP tools don't change. An agent's rights are the overlap of its person's role, the grant and the organisation's policy, resolved on every call. Add Client ID Metadata Documents, keep dynamic registration, and accept enterprise-managed authorization where supported.
- **Vaults** stay personal.
- **Deployment** starts with Docker Compose on one server. Kubernetes and a standby database follow when uptime or load needs them.

A trial on 2026-12-31 covered Postgres storage and search, isolation between organisations, crashes during a write, converter isolation in containers, restore, Keycloak sign-in and SCIM. Its results, and what it did not cover, are in the design page.

## 13. Acceptance criteria

The MVP is complete when the following observable outcomes pass:

1. A clean supported Linux or macOS installation starts one persistent localhost service with a working UI, API, and MCP endpoint.
2. Two named projects retain their identity after rename/restart, and their search, source, job, and context results remain separate unless the owner connects both projects; then only `projects`-scoped search and context, connections, topics and conflicts span them, within each client's scope.
3. The UI can set/test/replace/remove a provider API key (OpenAI or Anthropic) and a local server URL; the saved key never appears in browser storage, generated files, responses, exports, or logs.
4. A representative fixture from every committed format in section 6 extracts useful content, including scanned PDF and document-image OCR; unsupported, oversized, corrupt, and encrypted inputs fail clearly.
5. A public page and a downloadable document URL produce captured source versions, cited concept pages, working internal links, and refreshed index/log files.
6. Two overlapping sources enrich shared concepts; a contradictory source preserves both attributions or produces an explicit review item.
7. Repeating identical ingestion does not create duplicate pages or source versions. Refreshing changed content retains the earlier capture.
8. A source exceeding limits is never silently truncated or marked fully ingested.
9. Manual page creation/edit/preview/save work without an API key; a protected page is not overwritten by ingestion.
10. Two writers editing the same revision produce one accepted update and one actionable conflict, with no lost content.
11. At least two concurrent MCP clients discover tools, read/search pages, and obtain cited context packs; older-client compatibility is covered by the documented protocol matrix.
12. Context packs stay within the documented token budget, report truncation/empty results, and carry citations from one coherent project state without automatically expanding raw source captures.
13. A read-only client cannot mutate knowledge; an agent's page changes wait for review unless the owner allows direct publishing, and protected pages, moves and deletions always do; revoked tokens fail promptly; project-scoped operations never mix records from another project. Client credentials grant access to the owner's projects, while vault contents require separate disclosure approval.
14. Killing the service at each publication stage and restarting yields a complete old or new change set, without partially visible API/MCP state or duplicate publications.
15. An external valid Markdown edit appears after rescan; malformed content is reported and preserved on disk.
16. A bundle export passes the pinned OKF structural checks, retains source provenance, and is readable without MACE. Full-project export/import carries current project metadata and omits page history.
17. Unknown OKF metadata/types and valid v0.1 content survive import/edit/export; broken links appear as warnings.
18. Malicious Markdown, source prompt injection, traversal uploads, archive escapes, and private-network URL/redirect targets fail their relevant controls.
19. Missing keys, provider errors, rate limits, network interruption, and low-quality extraction show actionable status without corrupting published knowledge.
20. On a documented 4-core/8-GiB SSD reference machine with 10,000 pages and up to 100 MiB of normalized text in one project, warm page reads target p95 under 200 ms and ordinary searches under 500 ms. Record measured results; LLM latency is excluded.

21. Vault files and confidential metadata remain encrypted in durable storage; vault names are visible plaintext. Model extraction and agent imports use transient plaintext, while owner downloads and approved disclosures leave vault protection. Unlock passphrases and recovery keys never enter backend requests or URLs.
22. Vault tool responses contain no approval URL. The service can open the approval page on the owner's desktop, and the workspace shows pending requests to the paired owner. Approval requires vault selection/unlocking, exact document/field review, and explicit consent. Pairing or unlocking grants nothing. An unknown vault name is visible to the owner only. Completed pages can close without revoking collection.
23. File-size warnings appear before upload. Agent delivery enforces the 20 MiB file limit and reports size, decryption, missing-field, expiry, and other delivery errors through MCP without leaving failed requests pending.
24. Vault backup/restore, wrong-secret and tamper rejection, requester isolation, one-time collection, revocation, scoped cancellation, and exclusion from project exports are tested.

25. Named vaults have independent passphrases/recovery keys and isolated lock epochs; existing vaults remain readable. Web imports review PDF/OCR/model suggestions before encryption; MCP agents with the `vault` capability can submit their own fields for browser-approved import without another model call.

Use unit tests for storage/format rules and retrieval budgeting, integration tests for persistence/concurrency/MCP, browser tests for the main journeys, and a small reviewed ingestion corpus for extraction and synthesis quality. Mock provider responses for repeatable automated tests; run separately authorized live-model smoke tests before release. Publish measured format support and limitations.

## 14. Implementation sequence after approval

1. **Foundation:** Project registry, OKF read/write/validation, local credentials, revision-safe persistence, and service lifecycle.
2. **Browse/edit:** Project UI, Markdown reader/editor, search and portable import/export.
3. **Ingestion:** File/URL capture, supported converters/OCR, durable jobs, synthesis-provider Settings, synthesis, citations, and change-set review.
4. **Agent access:** MCP adapters, context packs, client capabilities, and multi-client concurrency verification.
5. **Release readiness:** Failure recovery, security/format fixtures, performance measurement, packaging, and operational documentation.

Implementation was authorized by the owner. The milestones above organize delivery and release validation.

## 15. Review points

The draft proposes the following defaults for review: canonical OKF v0.2 with v0.1 read compatibility; Python/React/SQLite; Linux-first localhost service; broad document support with the explicit exclusions in section 6; automatic publication of valid machine-managed pages with human-edited pages protected; read-only MCP credentials by default with optional ingest, page-proposal and vault capabilities; full-text retrieval before embeddings.

Later design work may refine individual API schemas or dependency versions, but a material change to these behaviors should update this specification first.

## 16. Sources

Primary references checked on 2026-10-23; normative format details are pinned above. Proposed MACE behavior is a product design decision unless explicitly attributed to a standard.

- [OKF annotated website specification](https://okf.md/spec/).
- [Canonical OKF v0.2 specification, immutable revision](https://github.com/GoogleCloudPlatform/open-knowledge-format/blob/0b87c52c6ef999286c745e19998fdfcd03d5dbee/SPEC.md).
- [Karpathy's LLM Wiki notes](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f).
- [MCP Streamable HTTP specification](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http).
- [OpenAI Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs?api-mode=responses) and [Response storage guidance](https://developers.openai.com/api/docs/guides/conversation-state).
- [Microsoft MarkItDown](https://github.com/microsoft/markitdown).
