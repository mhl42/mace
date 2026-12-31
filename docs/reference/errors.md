# Errors

Every error from the HTTP API and the MCP tools has the same shape:

```json
{"error": {"code": "PAGE_NOT_FOUND", "message": "Page not found.", "...": "details"}}
```

Over HTTP the status code is also set. Over MCP the tool result has `isError: true` and the same
object as structured content. Branch on `code`; `message` is for people and may change. Some
errors add details, such as `retry_after` (seconds), `capability`, `limit_bytes` or `jobs`.

A failed job keeps its error in the job (`get_job`) rather than raising it.

## Request errors

| Code | HTTP | Meaning | What to do |
| --- | --- | --- | --- |
| `VALIDATION_ERROR` | 400, 422 | An argument is missing, malformed or out of range. | Fix the request; the message names the field. |
| `AUTH_REQUIRED` | 401, 410 | No valid browser session, token or OAuth grant; 410 when a sign-in approval expired or MACE's address changed. | Pair the browser, or reconnect the agent. |
| `FORBIDDEN` | 403 | Not allowed: a missing capability (named in `capability`), a cross-origin request, an unknown Host, or an action only the owner may take. | Ask the owner to grant the capability in **Settings → Agent connections**, or use the browser. |
| `RATE_LIMITED` | 429 | Too many MCP calls from this connection. | Wait `retry_after` seconds. |
| `LIMIT_EXCEEDED` | 400, 413, 429 | A size, count or quota limit: see [Limits](limits.md). | Send less, split the input, or wait for jobs to finish. |
| `CAPACITY_EXCEEDED` | 400, 429 | Too much vault work at once. | Try again shortly, or collect waiting responses first. |
| `CONFLICT` | 409 | A name is taken, or a vault is in a state that forbids the change. | Choose another name, or fix the vault first. |
| `REVISION_CONFLICT` | 400, 409 | The page changed since you read it, or an idempotency key was reused for different input. | Read the page again and reapply the change; use a new key for new input. |
| `PAGE_IN_REVIEW` | 409 | The page already has a change waiting for the owner. `jobs` lists them. | Wait for the owner's decision, then propose again. |
| `PATCH_NO_MATCH` | 409 | `patch_page`: `old_text` is not in the page. | Read the page again. |
| `PATCH_AMBIGUOUS` | 409 | `patch_page`: `old_text` or a section heading matches more than once. | Add surrounding text, set `count`, or use a heading path such as `Setup > Install`. |
| `SCHEDULE_RUNNING` | 409 | A scheduled run is already starting. | Try again shortly. |
| `STAGING_MISSING` | 409 | The captured source behind a proposal is gone. | Ingest the source again. |

## Not found

All are HTTP 404. A project outside a connection's scope gives `PROJECT_NOT_FOUND`, exactly like
an unknown ID.

| Code | Not found |
| --- | --- |
| `PROJECT_NOT_FOUND` | Project, or a project this connection may not use. |
| `PAGE_NOT_FOUND` | Page, or a page named in `replaced_by` or a link. |
| `SECTION_NOT_FOUND` | Section heading in a page. |
| `SOURCE_NOT_FOUND` | Stored source or its capture. |
| `JOB_NOT_FOUND` | Job or batch in this project. |
| `TAG_NOT_FOUND` | Tag on any page. |
| `TOPIC_NOT_FOUND` | Topic across connected projects. |
| `CLIENT_NOT_FOUND` | Agent connection, or one that was revoked. |
| `REQUEST_NOT_FOUND` | Vault request, or one that expired. |
| `NOT_FOUND` | Vault. |
| `UPLOAD_NOT_FOUND` | Upload link: unknown, already used or expired. Ask for a new one with `create_upload`. |
| `INBOX_NOT_FOUND` | Inbox for messages between agents: not open, closed, or its agent may no longer use it. |

## Ingestion errors

These usually appear as the error of a failed job.

| Code | Meaning | What to do |
| --- | --- | --- |
| `FETCH_FAILED` | A URL could not be fetched, or the page needs a login. A private or local address is refused earlier, with `FORBIDDEN` or `VALIDATION_ERROR`. | Use a public URL, or send the text with `ingest_text`. |
| `UNSUPPORTED_FORMAT` | The file type is not supported, or the document is encrypted. | Convert it to a supported format, or remove the password. |
| `EXTRACTION_FAILED` | Conversion or OCR failed. | Check the file opens; for images, export a standard PNG or JPEG. Check that Tesseract is installed. |
| `EXTRACTION_EMPTY` | No useful text came out of the document. | Check the file is readable; scanned pages need OCR. |
| `EXTRACTION_UNAVAILABLE` | The sandboxed converter could not start. | Check the installation and the service log. |
| `PROVIDER_ERROR` | The model provider refused or failed: no model chosen, a bad key, or an API error. | Fix the provider settings; the message gives the provider's reason. |
| `PROVIDER_OUTCOME_UNKNOWN` | MACE stopped while waiting for the model. | Retry the job; the provider may already have charged for the call. |
| `INGESTION_FAILED` | An unexpected failure in the pipeline. | Retry; if it repeats, check the service log. |
| `CANCELLED` | The job was cancelled before it published. | None. |

## Vault errors

Besides the codes above, a vault request can fail with: `FILE_TOO_LARGE`, `DECRYPTION_FAILED`,
`DOCUMENT_UNAVAILABLE`, `FIELDS_UNAVAILABLE`, `FIELDS_NOT_FOUND`, `DELIVERY_FAILED`,
`REQUEST_EXPIRED`, `RESPONSE_EXPIRED`, `VAULT_LOCKED`, `VAULT_CHANGED` and `IMPORT_FAILED`. Each
message says what to do; most mean "request access again". See [Vaults](../guides/vaults.md).

## Service errors

| Code | HTTP | Meaning | What to do |
| --- | --- | --- | --- |
| `SERVICE_RUNNING` | 409 | Another MACE process uses this data directory. | Stop the other process, or use another `--data-dir`. |
| `RECOVERY_REQUIRED` | 503 | A publication was interrupted. | Restart MACE; it recovers the project at start-up. |
| `INTERNAL_ERROR` | — | An MCP tool failed unexpectedly. | The owner can find the cause in the service log. |
