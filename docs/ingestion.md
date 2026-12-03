# Add sources and knowledge to MACE

Select or create a project first. MACE has three distinct ways to add content: synthesize captured sources, write pages directly, or import an existing project/wiki bundle.

For passports, certificates, and confidential documents, use the separate
**Vault**. It encrypts files and metadata in the browser, supports documents up to
20 MiB, and lets you approve individual agent disclosures in the workspace.
Vault files do not enter the project ingestion and synthesis
pipeline. Vault imports can optionally reuse PDF/OCR converters and the configured model to suggest fields, without creating knowledge jobs. Agents can supply their own extracted fields through browser-approved vault imports. See the [vault guide](vault.md).

## Choose a workflow

| What you have | Browser workflow | MCP workflow | Uses MACE's OpenAI key? |
| --- | --- | --- | --- |
| Local documents or images | Project → Add knowledge → choose/drop files | No binary-file upload tool; upload in the UI or have your agent extract text and call `ingest_text` | Yes, for synthesis |
| Public web page or downloadable document | Add knowledge → Capture public URLs | `ingest_url` | Yes, for synthesis |
| Notes, pasted text, or agent-captured evidence | Add knowledge → paste text → Synthesize text | `ingest_text` | Yes, for synthesis |
| Finished knowledge page | Knowledge wiki → Create page / edit an existing page | `create_page` / `update_page` | No |
| Confidential document | Vault → extract/review fields → encrypt/save, or manual import | `request_vault_import` with fields extracted by the calling agent; owner approval required | Optional for web field extraction; no extra MACE model call for agent imports |
| Existing OKF or full MACE project ZIP | All projects → Import bundle | No project-import tool | No |

The synthesis dropdown selects the model used by **MACE**, independently of the connected agent's model. Source ingestion requires MACE's OpenAI API key and model. In **Settings & agents**, choose a model, save settings, then use **Test saved connection**; the test makes a small billable call. The dropdown is a curated list, not a live account-access check. Existing saved model IDs remain selectable even if they are outside the list. See the official model pages for [GPT-5.6 Terra](https://developers.openai.com/api/docs/models/gpt-5.6-terra), [GPT-5.4 Mini](https://developers.openai.com/api/docs/models/gpt-5.4-mini), and [GPT-6 Astra](https://developers.openai.com/api/docs/models/gpt-6-astra).

## Ingest through the browser

1. Open a writable project and choose **Add knowledge**.
2. Upload one or more files, submit public URLs (one per line), or expand the text entry section and enter a title and source text.
3. Follow the jobs shown on the page. Submitting a source queues work; it does not mean the source has already been published.
4. Inspect completed pages in the wiki and captured evidence in **Source library**. Use **Read extraction** to check converted text and **Original** to download the capture.
5. If a job needs review, open **Review changes**, inspect the proposal, and accept or reject it. Protected content, conflicting revisions, or synthesis uncertainty can require review. A source that changes a page with evidence from other sources always requires review: the job warning names those pages. This rule does not depend on the model's own judgment.

Each item in a batch has its own result. A failed item does not roll back other successful items. Archived projects cannot ingest or edit content.

## Ingest through MCP

Use a client token with **Read and write** capability. Call `list_projects` first and retain the intended project ID. These are tool argument examples; your MCP client wraps them in protocol messages.

Capture text with `ingest_text`:

```json
{
  "project_id": "PROJECT_ID",
  "title": "Release procedure.md",
  "text": "# Release procedure\n\nRun staging checks before production. Record the release owner.",
  "idempotency_key": "release-procedure-v1"
}
```

Capture a public page or document with `ingest_url`:

```json
{
  "project_id": "PROJECT_ID",
  "url": "https://example.com/guide.pdf",
  "idempotency_key": "public-guide-v1"
}
```

Replace the example URL with an accessible public resource. Both tools return a job with an `id`. Poll `get_job` with `project_id` and `job_id` until it reaches `completed`, `needs_review`, `failed`, or `cancelled`. Inspect its warnings, affected pages, error, and usage. `cancel_job` requests cancellation before publication; it cannot undo a completed publication or an API charge already incurred.

Reuse the same idempotency key only when retrying the same submission. Reusing it with changed content produces a conflict. Previously completed identical captures can be reused without another synthesis call. Review approval, explicit retry of failed jobs, and file replacement are browser workflows; the current MCP tools do not expose those actions. To refresh a URL through MCP, submit the same URL with a new idempotency key so MACE fetches it again.

MCP ingestion does not read a local file path from the caller's machine. For PDFs, Office files, or images, the UI preserves the original binary capture. If an agent extracts a file itself and submits `ingest_text`, MACE preserves that supplied text as the capture, not the original file. Include the original source name or URL in the submitted text when useful for provenance.

## What runs locally and what goes to OpenAI

MACE fetches public URLs and extracts documents locally. It then sends the extracted text and relevant existing project excerpts to OpenAI using the API key and model configured in MACE. MACE validates the response and either publishes it or requests review. Sources and generated concepts become available together after validation; rejected, failed, or cancelled work leaves published knowledge unchanged.

The calling agent may separately spend tokens reading or preparing a source. Its OAuth grant or manual MCP token grants access but does not pay for MACE's synthesis. Search, reading, context retrieval, direct page writes, and bundle imports do not invoke MACE's synthesis provider.

## Let the agent write finished pages

An agent can synthesize knowledge using its own model, then call `create_page` or `update_page`. MACE stores and validates the supplied Markdown without a second OpenAI synthesis call. Agent-authored pages must include source provenance in OKF frontmatter, for example:

```markdown
---
type: Concept
title: Deployment checks
sources:
  - resource: https://example.com/release-policy
---
# Deployment checks

Run staging checks before production.[^policy]

[^policy]: Release policy, deployment section.
```

Use real evidence and replace the example reference. `create_page` takes `project_id`, `concept_id` (for example `concepts/deployment-checks`, without `.md`), `markdown`, and `idempotency_key`. For `update_page`, first read the page and send its current `revision` as `expected_revision`; stale writes fail instead of overwriting intervening edits. Direct page creation does not capture or version the referenced original document as a source-library item. Browser manual edits protect pages from automatic replacement by default. Edits replace the current page without retaining previous page versions. The `revision` hash only prevents stale writes; it is not a saved history entry.

## Supported sources

| Source | Extensions / behavior |
| --- | --- |
| Plain text and Markdown | `.txt`, `.md`; UTF-8 text |
| HTML | `.html`, `.htm`; extracts text/headings, removes scripts; does not run JavaScript |
| PDF | `.pdf`; extracts text, uses Tesseract OCR for pages with little text; encrypted PDFs are rejected |
| Word | `.docx`; paragraphs and tables |
| PowerPoint | `.pptx`; slides, tables, and speaker notes |
| Excel | `.xlsx`; sheet rows; formulas retained as text, never evaluated; one million cells per sheet maximum |
| CSV | `.csv`; rows and cells |
| JSON and XML | `.json`, `.xml`; validates and preserves textual content; XML entities are not expanded |
| EPUB | `.epub`; chapters in reading order |
| Images | `.png`, `.jpg`, `.jpeg`, `.tif`, `.tiff`; Tesseract OCR, including multipage TIFF |
| Public URLs | One public HTTP(S) page or supported downloadable document per URL; no recursive crawl |

OCR needs Tesseract with English language data. Images are streamed directly to the OCR engine; missing language data, engine failures, and empty recognition produce explicit errors. For a safe PNG/PDF installation check without private documents, run `.venv/bin/python scripts/check-ocr.py`. OCR warnings and low-confidence text should be checked against the original. Legacy `.doc`, `.xls`, and `.ppt`, email mailbox files, audio/video transcription, arbitrary ZIP archives of documents, folders, and authenticated website capture are not supported intake formats. Export or convert them to a supported format first. ZIP is reserved for project/OKF bundle import, not document extraction.

URL capture accepts public addresses on ports 80/443. It blocks local/private networks, credential-bearing URLs, and redirects to private hosts. It does not use browser cookies, sign in, or render JavaScript applications. For a page you can access only in a browser, export a supported document or submit the relevant text yourself.

## Limits, updates, and imports

Default intake limits are **50 MiB per item**, **20 items per file/URL batch**, **200 PDF pages or image frames**, and **100,000 normalized source tokens**. MACE's `byte-v1` tokenizer counts UTF-8 bytes, not an LLM's tokenization. The synthesis input budget defaults to 100,000 byte-v1 tokens including instructions and context; output defaults to 12,000 provider tokens. A source close to the input budget may need splitting to leave space for context. Oversized sources fail with guidance; there is no automatic chunked synthesis.

URL fetching defaults to 60 seconds and five redirects; extraction defaults to five minutes. Local administrators can adjust bounded `MACE_*` limits before startup, while synthesis budgets are editable in Settings. See the README's local-limits section. Changes to service environment variables require a restart.

To correct a file, use **Add replacement version** in **Source library**. To refresh a URL source, submit that same URL again from **Add knowledge** or through `ingest_url` with a new idempotency key. Earlier captures remain available under the same source identity; unchanged completed captures are reused. Failed jobs offer **Retry**. After an interrupted provider request with an unknown outcome, retrying may incur another charge.

For an existing wiki, use **Import bundle** from **All projects** with an OKF ZIP or full MACE export. Import creates a new project after checking paths and content; it does not merge into the selected project or regenerate concepts. Full exports add current project metadata to the portable Markdown and source assets. Page history is not retained or exported; legacy history in an imported full export is skipped with a warning. Exports exclude global API keys, client credentials, and in-flight jobs. Editing managed Markdown directly on disk is also detected by polling, but it does not enqueue source synthesis.
