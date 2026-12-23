---
name: mace-remember
description: Add knowledge to the user's MACE knowledge base, and offer to. Use when the user asks to remember, save, record or add something to MACE, or shares a document, notes or a link to keep. Also use, to offer a save, when the user settles a decision, confirms a fact or procedure, or answers a question about their work, clients or projects in a way worth keeping, especially when it changes something read from MACE earlier. Not for general knowledge, coding or writing help, or small talk.
---

# Add knowledge to MACE

In MACE you do not write knowledge pages yourself to store information. You send the material in as a **source**; MACE stores it and its own synthesis turns it into cited pages, or proposes changes for the owner to review.

## Offer to save

When the user settles something worth keeping, such as a decision with its reason, a confirmed fact about a client or project, a procedure, or a correction to what MACE says, offer once, in one line, at the end of your reply. Send nothing until they say yes.

- Name the project and what you would send: "Save this decision (pricing moves to annual plans) to MACE, project Acme?"
- If it changes or contradicts a page you read from MACE in this conversation, say so: "This replaces what the Pricing page says; send it so MACE updates that page?" Updating works the same way as adding: send the decision as a source, and MACE's synthesis revises the cited pages for the owner to review. Do not rewrite the page yourself.
- Offer once per decision. Several settled points in a row make one offer that covers them all. If the user declines or ignores it, do not ask again about the same thing.
- Do not offer in the middle of a task you are still carrying out, for general knowledge, coding or writing help, or for things already in MACE unchanged.

## Steps

1. **Pick the project** the knowledge belongs to (the server instructions list them; `list_projects` has them all). If none fits, ask: only the owner creates projects.
2. **Send it in.**
   - Text you have (notes, a decision, a summary of this conversation, a pasted document): `ingest_text` with a clear `title` and the full text. Write it so it stands on its own: who, what, when, why, and where it came from.
   - Several texts: `ingest_texts`, up to 20 at once.
   - A file on this computer (PDF, Word, Excel, PowerPoint, XBRL, HTML, an image): `create_upload` with the file's name, then send the file to the returned `upload_url` with HTTP PUT, for example `curl -sS --fail-with-body -T <file> '<upload_url>'`. The answer is the job. MACE keeps the original file and converts it itself, so do not extract its text first. The link works once, for 15 minutes; if it fails or expires, ask for a new one. Without a shell or HTTP client, send the text with `ingest_text` instead.
   - A public web page: `ingest_url`. Private and local addresses are refused; for those, ingest the text instead.
   - Pass an `idempotency_key` when you might retry, so a retry does not queue a duplicate.
3. **Do not wait.** Each call (or upload) returns a job at once, and MACE writes the pages in the background, which can take minutes. Tell the user in one line what you sent, to which project, and that it is queued, then carry on with the task.
4. **Check later, only when it matters.** Call `get_job` when you need the result (to answer from the new pages) or the user asks, not in a loop:
   - `completed`: the pages were written; name them to the user.
   - `needs_review`: the change waits in the owner's **Reviews** in MACE; tell the user.
   - `failed`: report the error; do not retry blindly.
   - still queued or running: say so and check again later, not straight away.

## Do not

- Do not use `create_page` to store raw notes: an ingested source is kept and cited, a hand-written page is not.
- Do not send passwords, keys, tokens or other secrets as sources. MACE has a separate encrypted vault for those, which the owner manages.
- Do not save something the user did not agree to keep: an offer is not a yes.
