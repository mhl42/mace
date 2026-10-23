# MACE — Multi-Agent Context Engine

MACE is a planned local service for building and maintaining project knowledge bases that people and AI agents can share. Documents and URLs become interconnected, source-backed Markdown wikis, accessible through a browser and a local MCP interface.

**Status: specification draft. No application has been built yet.** Review [spec.md](./spec.md) before implementation begins.

## Planned MVP

- One user, multiple agent clients, and separately named projects.
- A persistent localhost service with a browser UI and MCP endpoint.
- Portable Markdown knowledge bases using the Open Knowledge Format.
- File and URL ingestion with document extraction and OpenAI-assisted synthesis.
- OpenAI API-key and model configuration through UI Settings; credentials remain server-side.
- Wiki browsing, full-text search, citations, backlinks, and manual Markdown editing.
- Revision history, conflict-safe agent writes, and protection for human-edited pages.
- Project export/restore and a design that can later support multiple users and project permissions.

The proposed format baseline is [canonical OKF v0.2](https://github.com/GoogleCloudPlatform/open-knowledge-format/blob/0b87c52c6ef999286c745e19998fdfcd03d5dbee/SPEC.md), with v0.1 read compatibility. The [OKF website guide](https://okf.md/spec/) currently describes v0.1 Draft.

## Proposed architecture

Python/FastAPI provides the service and ingestion pipeline, React/TypeScript provides the UI, and the official Python MCP SDK provides agent access. Markdown files are the knowledge source of truth; SQLite holds operational state and rebuildable search indexes. The first supported service target is Linux on localhost.

Multiple agents share knowledge through MACE; the MVP does not require an agent-orchestration framework. Reading, search, and manual editing are local. LLM-assisted ingestion sends extracted source content and relevant project excerpts to OpenAI using the user's configured key.

## Scope and limitations

Document support is broad but explicit: the proposed MVP covers text/Markdown/HTML, PDF with OCR fallback, DOCX/PPTX/XLSX, CSV/JSON/XML, EPUB, and common document images. See the [format matrix and limits](./spec.md#61-document-and-url-coverage) for exclusions and failure behavior.

Cloud/VPS deployment, multi-user accounts and roles, embeddings, authenticated-site crawling, and audio/video transcription are future work. There are no installation or run commands available yet.

## Repository contents

- [spec.md](./spec.md): Product scope, OKF storage, ingestion, UI, MCP contract, concurrency, architecture, security, acceptance criteria, and delivery sequence.
- [README.md](./README.md): Project overview and current status.

The repository contains documentation only. Runtime knowledge bases, source uploads, API keys, and client credentials must remain outside the source repository when implementation begins.

## Next step

Review and approve the specification. Application scaffolding, implementation, and deployment begin only after that review.
