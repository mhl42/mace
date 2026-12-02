# Encrypted document vaults

Open **Vault** in the sidebar. Choose **New vault**, give it a name, and create a
unique passphrase of at least 12 characters. Each vault has its own random key,
passphrase, recovery key, encrypted catalog, and documents. Save each recovery key
separately from MACE and its backups. Neither MACE nor an agent can reset a lost
passphrase without that vault's recovery key.

Pairing the browser gives access to the workspace. It does not unlock any vault. Choose a vault using the selector; switching vaults locks the
previous one. **Manage vault** offers renaming and, after unlocking, deletion.
Names must be unique, ignoring case. Up to 32 vaults are supported. An existing
single vault appears automatically as **Personal**, with its original passphrase,
recovery key, and documents. Vault names are visible while locked and are stored
as plaintext; avoid putting confidential details in the name.

## Import and review fields

After unlocking, choose a file and optionally enter a title and tags. **Extract
fields with the configured model** is enabled by default. Click **Extract fields
and review** to read the document using the same bounded converters as knowledge
imports. PDFs use embedded text where available, with OCR for scanned pages;
images use OCR. OCR requires Tesseract and English language data, as described in
[the ingestion guide](ingestion.md).

Extraction sends the document's extracted text through the local API to your
configured OpenAI model, using the key, model, and budgets saved in **Settings &
agents**. It makes a billable model request. The request uses structured output,
`store=false`, no conversation, and no tools. This disables response storage; it
does not promise that the provider has no other retention. The original file is
not uploaded to OpenAI by this flow. Progress, errors, and the number of fields
found appear beside the import controls. Review warnings and correct the suggested
fields before clicking **Encrypt and save document**. Nothing is added to the vault
until that final step. Model and OCR suggestions can be wrong.

Typical fields include `passport_number`, `full_name`, `date_of_birth`,
`nationality`, `issuing_country`, `issue_date`, `expiry_date`,
`certificate_number`, and `issuing_organization`. Suggestions omit missing values
rather than guessing. Edit fields as `name=value`, one per line. Up to 20 fields
are supported, with names up to 100 characters and values up to 4096 characters.
Line breaks in suggested values are flattened for this editor.

To store a file without sending its contents to a model, turn extraction off and
enter fields manually. Unsupported documents, missing OCR dependencies, model
failures, or budget limits leave the file available for manual import. Empty OCR
and model responses with no fields report an explicit error instead of appearing
to finish successfully. OCR streams images to Tesseract without writing another
PNG; large scans do not hit the converter’s separate 8 MiB output-file limit. The
extraction endpoint does not create a project, knowledge source, job, index entry,
or audit record. It accepts at most two concurrent extractions. Conversion uses
a private temporary directory, preferably memory-backed `/dev/shm` on Linux,
removed after success, failure, or cancellation; other hosts may temporarily write
plaintext to their system temporary directory. Model input and suggestions remain
transient in the service and browser.

For an installation check, run `.venv/bin/python scripts/check-ocr.py` from the
repository directory. It generates its own PNG and scanned PDF and reports OCR
failures without opening private documents or making model calls. See the
[macOS troubleshooting steps](macos-setup.md#troubleshooting-and-checks).

Search matches titles and tags only in the unlocked browser. Downloads produce
ordinary decrypted files. Uploaded files are downloaded, never rendered as active
content under the MACE origin.

Each vault holds up to **200 documents**, **20 MiB per file**, and **64 MiB of
encoded encrypted data**. Choosing a larger file warns immediately and disables
import. If a server advertises a smaller agent retrieval limit, the UI also warns
that only fields can be shared above that limit.

A vault locks after five minutes without keyboard/pointer activity, when its tab
becomes hidden, on reload, or when leaving its screen. Locking drops references to
keys and decrypted metadata, cancels browser work, and asks the server to clear
uncollected disclosures from that vault. Other vaults' approvals remain available.
Delayed approvals using the previous vault epoch fail. Network failures can delay
server clearing; independent expiry still applies. JavaScript and Python cannot
guarantee secure memory erasure. Memory, swap, crash dumps, browser extensions,
and host malware remain within the device trust boundary.

## Agent access

MCP read/write permissions grant no automatic access to encrypted content. There
is no tool to discover vaults, documents, titles, or stored fields. An agent can
supply a `vault_name` already provided by the user, or omit it so the owner can
choose. Requests show the connection name, ID, agent-stated purpose, and exact
requested access. The purpose is descriptive, not an enforceable restriction on
later use.

```json
{"name":"request_vault_access","arguments":{"purpose":"Complete a visa application","mode":"fields","fields":["full_name","passport_number","expiry_date"],"vault_name":"Travel"}}
```

The response contains a request ID, status, expiry, limits, and an `owner_action`
text. It contains no approval link. A link that an agent shows cannot be told
apart from a link to a look-alike page that asks for your passphrase, so MACE
gives agents nothing to pass on. Instead, the service opens the approval page in
your default browser. The address comes from the service's own configuration and
never passes through the agent. This works for the foreground server and the macOS
background service. It does not work for the Linux systemd service or a session
without a display. MACE opens at most one page each 10 seconds, so an agent cannot
flood your browser; further requests wait in the workspace. Switch the behavior off
under **Settings & agents → Vault requests**.

You can always open the workspace yourself: the sidebar shows a
count on **Vault**, a banner reports the waiting request, and **Vault → Agent
access requests** lists it. A request for a different vault has a **Review
request** link to its focused page. **Never type a vault passphrase or recovery
key on a page that an agent opened or linked.** A page that opens by itself is not
proof of its origin, because an agent with shell access on your account can also
open a browser tab. Before you type a secret, check that the address bar shows your
MACE address (normally `127.0.0.1:7820`).

A `vault_name` that matches no vault is not an error for the agent: it receives
the same pending response, so it cannot probe which vault names exist. The request
shows you the unknown name. Deny it unless one of your vaults is the correct source.

The approval lets the owner choose a vault unless one was requested, and asks for
its passphrase or recovery key. Decryption happens in the browser. An unpaired
browser shows the pairing screen and no request details. Pairing and unlocking
never approve access. Choose a document, review the
exact fields or complete file, and explicitly share once. Denial requires no
unlocking. Secrets never enter URLs, backend requests, or agent conversations.

```json
{"name":"collect_vault_response","arguments":{"request_id":"ID_FROM_REQUEST"}}
```

For complete files use `mode: "document"` and omit `fields`. The payload contains
`filename` and `data_base64`; field responses contain only the approved `fields`
map. Field names must match the stored names exactly. Missing fields cannot be
approved.

The focused page clears unlocked state after a decision. Closing a completed page
preserves the collectible response; leaving during an active delivery cancels only
that request. Unknown, expired, revoked, or already-decided URLs offer no approval
form. A remembered browser session never remembers a vault key.

## Agent imports

A writable MCP connection can extract document fields using its own PDF, OCR,
and model capabilities, then call:

```json
{"name":"request_vault_import","arguments":{"purpose":"Store my passport","filename":"passport.pdf","data_base64":"BASE64_FILE_BYTES","fields":{"passport_number":"EXTRACTED_VALUE"},"title":"Passport","tags":"identity","vault_name":"Travel"}}
```

`purpose`, `filename`, `data_base64`, and `fields` are required; `fields` may be
empty. The file must be nonempty and at most 20 MiB. `title`, `tags`, and
`vault_name` are optional. Use concise snake_case field names and preserve exact
identifiers. No host filesystem paths or passphrases are accepted. This operation
makes no additional model call through MACE.

No approval link is returned. MACE opens the import review page itself when it can;
otherwise open **Vault** in the workspace and choose **Review document import**. The owner chooses/unlocks the destination vault,
reviews the agent-supplied fields, edits them if needed, and clicks **Encrypt and
save to vault**. Only the browser encrypts the file and catalog. The server checks
the pending request, selected vault, epochs, and expected revision before an
atomic encrypted snapshot write. Stale or duplicate decisions cannot overwrite a
newer vault. Unlocking alone saves nothing. The agent polls
`collect_vault_response` for a one-time receipt:

```json
{"status":"approved","payload":{"imported":true,"vault_name":"Travel"}}
```

The receipt contains no file or confidential fields and survives subsequent
locking. Incoming import plaintext is held only in bounded process memory until
approval, denial, failure, expiry, revocation, or shutdown. It is never placed in
knowledge jobs or durable storage. The owner-only request-document endpoint serves
the pending file to the approval page without granting the agent any read access.
A failed import reports `IMPORT_FAILED` to the calling agent.

## Expiry and delivery limits

Requests expire after five minutes. Approved results are collectible once by their
requesting connection for at most 60 seconds, or until the original request
deadline, whichever comes first. Pending polls return `pending`; denial returns
`denied`. A lost collection response cannot be replayed.

Failures return MCP `isError: true` with a code and message in
`structuredContent.error`. Examples include `FILE_TOO_LARGE`, `DECRYPTION_FAILED`,
`FIELDS_UNAVAILABLE`, `DOCUMENT_UNAVAILABLE`, `DELIVERY_FAILED`, `IMPORT_FAILED`,
`VAULT_LOCKED`, `VAULT_CHANGED`, `CAPACITY_EXCEEDED`, `REQUEST_EXPIRED`, and
`RESPONSE_EXPIRED`. Failed requests are terminal. Browser error reports use fixed
codes without local exception text. When the browser cannot report an error,
server expiry still ends the request. Expired plaintext is removed on use or by a
five-second cleanup task; a small error remains collectible for another 60 seconds.
Revocation disallows use immediately. Collected or forgotten requests return
`NOT_FOUND`. Restart forgets all requests. There is no unattended access.

Three requests per connection and 32 overall are allowed. Complete documents
support 20 MiB decoded, with about 26.7 MiB plus metadata allowed for base64 JSON.
The MCP transport accepts base64-expanded imports at this limit. Field disclosures
are capped at 1 MiB of JSON. Pending import payloads and approved, uncollected
responses share a **64 MiB aggregate memory budget**. Individual MCP clients may
impose smaller limits. Disclosed information can enter agent/provider context,
logs, or saved conversations; revocation cannot retract it.

## Backup, recovery, and deletion

**Encrypted backup and restore** downloads the selected vault as a portable
`mace-vault-<name>.encrypted.json`, excluding names from the envelope and omitting agent requests. Each vault needs
its own backup and passphrase or recovery key. Full operational data-directory
backups include all encrypted vaults; project and OKF exports exclude them.

Restore authenticates the catalog and every file, verifies sizes, then atomically
replaces only the selected vault. Replacement requires an explicit checkbox and
uses revision conflict protection. To restore a backup as another vault, choose
**New vault**, enter a unique name, and use the backup form. Renaming does not
change its passphrase or recovery key.

Recovery unlocking also permits passphrase changes. These rewrap the same vault
key; the recovery key remains valid. Older backups retain their old passphrase.
A lost or compromised recovery key requires a fresh vault and document transfer;
there is no recovery-key rotation UI. Deleting a document or vault removes its
current stored snapshot, without erasing backups, downloads, OS snapshots, or
copies previously disclosed.

## Storage and cryptography

New vaults are stored atomically at `<data-dir>/vault/<opaque-id>.json`, outside
project directories, with owner-only permissions. The outer object holds the
plaintext vault name and its version-1 encrypted envelope. The legacy
`vault/encrypted.json` remains readable as **Personal**; migration does not require
re-encryption. Ciphertext sizes and document counts are visible. Every mutation
writes a complete snapshot.

Each envelope contains a random 128-bit cryptographic vault ID, random salt, fixed
KDF identifier, two protected copies of an independent random 256-bit vault key,
an encrypted catalog, and ciphertexts keyed by random document IDs. Filenames,
titles, tags, catalog sizes, and fields are encrypted. Cryptography uses:

- Argon2id v19, 64 MiB, three passes, four lanes, 32-byte output, 16-byte random
  salt, and pinned `@noble/hashes` in a cancellable Web Worker.
- Native Web Crypto AES-256-GCM, random 96-bit IVs, 128-bit authentication tags,
  and AAD `mace-vault:1:<vault-id>:<role>` for `catalog`, `document:<id>`,
  `password`, and `recovery`.
- Independent passphrase-derived and random recovery wrapping keys. Recovery
  keys are 32 random bytes encoded as base64; active CryptoKeys are non-exportable.
- SHA-256 revisions for concurrency; server schemas validate envelope shape and
  limits, while the browser authenticates ciphertext.

The server cannot decrypt stored vaults. Passphrases, recovery keys, and decrypted
catalogs never reach it. Explicit field extraction, incoming agent imports, and
approved disclosures are the plaintext transport exceptions. Browser routes use
paired-owner sessions, Host/Origin and Fetch Metadata enforcement, CSRF checks, CSP,
and `Cache-Control: no-store`. The service remains loopback-only HTTP. Pairing keeps
agents and other local accounts out of the owner APIs; a process that runs as your
own OS account stays inside the trust boundary. It is not a multi-user
authentication system. Encryption protects copied storage and backups without their secrets,
not a compromised host or frontend. Full-disk encryption adds protection for
runtime data and temporary conversion workspaces. The implementation has not had
an independent cryptographic audit.

References: [OpenAI Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs),
[Responses storage control](https://developers.openai.com/api/docs/guides/migrate-to-responses),
[Argon2 RFC 9106](https://www.rfc-editor.org/rfc/rfc9106.html),
[noble-hashes](https://github.com/paulmillr/noble-hashes), and
[Web Crypto AES-GCM](https://developer.mozilla.org/en-US/docs/Web/API/AesGcmParams).
