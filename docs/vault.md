# Encrypted document vault

Open **Vault** in the sidebar and create a unique passphrase of at least 12
characters. Save the generated recovery key separately from MACE and your backup.
Pairing the browser does not unlock the vault. Neither MACE nor an agent can reset
the passphrase without the current passphrase or recovery key.

Upload a document, optionally adding a title, tags, and confidential fields as
`name=value`, one per line. Fields are entered manually; the vault does not run
OCR, document extraction, or model synthesis. Search matches titles and tags only
in the unlocked browser. Downloads produce ordinary, decrypted files; protect
those files separately. Uploaded files are downloaded, never rendered as active
content under the MACE origin.

Documents can be stored and shared with agents up to **20 MiB per file**. Choosing
a file above the storage limit shows a warning immediately and disables upload.
If the server advertises a smaller agent retrieval limit, files above that limit
also show a warning before upload, explaining that only selected fields can be
shared. The browser uses the server's advertised limits for these checks.

The vault locks after five minutes without keyboard/pointer activity, when its tab
becomes hidden, on reload, and when leaving the Vault screen. Locking drops browser
references to keys and decrypted metadata, cancels key derivation, and asks the
server to clear approved, uncollected disclosures. The server also rejects delayed
approval requests from before that lock. Network failure can prevent immediate
server clearing; the server's independent expiry still applies. JavaScript and
Python do not guarantee secure memory erasure; memory, swap, crash dumps, browser
extensions, and host malware remain part of the device trust boundary.

## Agent use

Existing MCP read/write permissions grant no automatic vault content access. There
is no tool to discover vault documents, titles, or fields. An authenticated agent
can request a disclosure; you select the document and approve the exact requested
fields or the entire file in the browser. Requests appear under **Vault → Agent
access requests**, including the configured client name, connection ID, and
agent-stated purpose. The purpose is descriptive, not an enforceable restriction
on the agent's later behavior.

Each `request_vault_access` response includes an `approval_url` such as
`http://127.0.0.1:7820/?vault_request=<request-id>`, using the service's configured
host and port. The agent can open it with its client's browser-opening capability
or present it as a clickable link. MACE does not launch a browser on the server.

The focused page pairs the browser if needed, displays the requesting connection,
agent-stated purpose, and requested access, and asks for the vault passphrase (or
recovery key). Decryption happens locally in that page. After unlocking, choose
the document and review the exact fields or full-file disclosure before explicitly
approving. Opening the link, pairing, and unlocking do not approve access. Denial
is available without unlocking. The passphrase and recovery key never enter the
URL, backend requests, or agent conversation.

The focused page clears its unlocked state immediately after approval or denial.
Its approved response remains available for the agent's one-time collection even
after the page is closed. Hiding/leaving the page during an active delivery cancels
only that request; unrelated approvals remain available. Expired, revoked,
already-decided, and unknown requests do not offer an unlock/approval form.
Reloading a remembered, paired browser still requires unlocking again.

Example MCP calls:

```json
{"name":"request_vault_access","arguments":{"purpose":"Fill the passport section of the visa application","mode":"fields","fields":["name","number","expiry_date"]}}
```

```json
{"name":"collect_vault_response","arguments":{"request_id":"ID_FROM_REQUEST"}}
```

To request a whole file, use `mode: "document"` and omit `fields`. Responses contain
`filename` and `data_base64`. Field responses contain only the approved `fields`
map; they omit other metadata and the file. Field names must match the manually
entered names exactly. Missing fields cannot be approved.

Requests expire after five minutes. An approved result expires after at most 60
seconds (or the original request deadline, whichever is sooner), and can be
retrieved once by its requesting connection. Pending polls return `pending`;
approval returns `approved` with a payload; denial returns `denied`. Delivery
failures return an MCP tool error (`isError: true`) with a specific code and message
in `structuredContent.error`, as well as the current file limits. Codes include
`FILE_TOO_LARGE`, `DECRYPTION_FAILED`, `FIELDS_UNAVAILABLE`, `DOCUMENT_UNAVAILABLE`,
`DELIVERY_FAILED`, `VAULT_LOCKED`, `VAULT_CHANGED`, `CAPACITY_EXCEEDED`,
`REQUEST_EXPIRED`, and `RESPONSE_EXPIRED`. A failed request is terminal: correct
the problem and request access again rather than continuing to poll it.

The browser reports delivery failures using fixed error codes, without sending
local exception text, filenames, or document contents. Server validation failures
also end the request with an error visible to its requesting agent. Locking during
an active browser delivery cancels that delivery. If the connection fails so that
the browser cannot report an error, server-side expiry still ends the request.
Expired plaintext is removed immediately on use or by the cleanup task; the small
error result remains available for up to another 60 seconds. Revoked connections
lose access immediately. Already collected or forgotten requests return
`NOT_FOUND`. A lost collection response cannot be replayed;
request access again. Locking, vault mutations, revocation, and process restart
invalidate uncollected approvals. There is no standing or unattended access: the
owner must open the vault and approve each disclosure. Denial is available while
locked. Browser inactivity does not cancel pending, undecided requests.

Only approved plaintext is sent from the browser through the local MACE process
to the agent. The server holds it in memory, without storing it in SQLite, wiki
files, jobs, or audit logs. A five-second cleanup task removes expired plaintext
and revoked entries; expiry and revocation are also checked on use. Limits are
three outstanding requests per connection and 32 overall. Full-file responses
support 20 MiB of decoded bytes, with a separate JSON/HTTP allowance for base64
expansion and metadata (about 26.7 MiB). Field responses remain capped at 1 MiB
of JSON. A 64 MiB aggregate budget bounds approved, uncollected responses; excess
deliveries fail with `CAPACITY_EXCEEDED` until other responses are collected or
expire. Individual MCP clients may impose additional response/context limits.

Once disclosed, information may enter agent/provider context, logs, or saved
conversations. Revocation cannot retract that information. A client with broad
filesystem or execution access to your OS account is outside the protection
provided by MACE's API permissions.

## Backup, recovery, and deletion

**Encrypted backup and restore** downloads a portable `mace-vault.encrypted.json`.
It contains encrypted documents, catalog, and protected keys. It excludes agent
requests and disclosures. A full operational backup of MACE's data directory also
includes the encrypted vault; ordinary project and OKF exports exclude it.

Restore accepts either the backup's passphrase or recovery key, authenticates the
catalog and every document, verifies sizes, and atomically replaces the encrypted
vault only after successful verification. Replacing an existing vault requires an
explicit checkbox. Concurrent changes return a conflict instead of overwriting
them; lock and unlock again to load the current revision. A backup can also be
restored into an installation with no existing vault.

Recovery-key unlocking also permits changing the passphrase under **Change vault
passphrase**. Changes rewrap the same random vault key; they do not rewrite each
document. The recovery key remains valid. Old backups retain their old passphrase
and recovery access. Lost or compromised recovery keys currently require creating
a fresh vault and transferring documents; there is no recovery-key rotation UI.

Deletion removes a document from the current encrypted snapshot. Existing backups,
downloaded copies, OS snapshots, and copies already shared with agents retain it.
This is not a secure-erasure guarantee.

## Format and implementation boundaries

The version-1 envelope is stored atomically at `<data-dir>/vault/encrypted.json`,
outside project directories, with owner-only permissions. It contains a random
128-bit vault ID, fixed KDF identifier, random salt, two protected copies of a
random 256-bit vault key, an encrypted catalog, and document ciphertexts keyed by
random 128-bit IDs. Filenames, titles, tags, sizes in the catalog, and confidential
fields are encrypted. The outer format exposes document counts and ciphertext
sizes. Vault capacity is 64 MiB encoded, at most 200 files, and 20 MiB per file.
Each change writes a complete snapshot; this first version targets small personal
document collections rather than large archives.

Cryptography runs in the browser:

- Argon2id v19, 64 MiB, three passes, four lanes, 32-byte output, and a random
  16-byte salt, using pinned `@noble/hashes` in a cancellable local Web Worker.
- Native Web Crypto AES-256-GCM, fresh random 96-bit IVs, 128-bit authentication
  tags, and additional authenticated data `mace-vault:1:<vault-id>:<role>`.
  Roles are `catalog`, `document:<document-id>`, `password`, and `recovery`.
- Passphrase-derived and random recovery keys independently protect the vault
  key. The recovery key is 32 random bytes encoded as base64. Active CryptoKeys
  are non-exportable. Temporary byte buffers are cleared where practical.
- Envelopes use optimistic concurrency with the SHA-256 revision of the stored
  JSON. Server schemas enforce opaque IDs, encoding, bounds, and versioning;
  authentication of ciphertext occurs in the browser.

The vault has no server-side decryption capability. Passphrases, recovery keys,
and decrypted catalogs are not sent to the backend. Browser APIs use existing
paired-owner authentication, Origin/Host enforcement, CSRF checks, CSP, and
`Cache-Control: no-store`. Approved agent results are the explicit exception to
ciphertext-only transport. The endpoint remains loopback-only HTTP, as elsewhere
in MACE; this does not introduce a remote service or sync protocol.

This protects a copied data directory or encrypted backup without its secret.
It does not protect an unlocked browser or a compromised host/frontend. MACE
serves the JavaScript that handles keys, so trusted application code remains
essential. Full-disk encryption supplies another layer for local runtime data.
This implementation has not undergone an independent cryptographic audit.

References: [OWASP cryptographic storage](https://cheatsheetseries.owasp.org/cheatsheets/Cryptographic_Storage_Cheat_Sheet.html),
[Argon2 RFC 9106](https://www.rfc-editor.org/rfc/rfc9106.html),
[noble-hashes](https://github.com/paulmillr/noble-hashes), and
[Web Crypto AES-GCM](https://developer.mozilla.org/en-US/docs/Web/API/AesGcmParams).
