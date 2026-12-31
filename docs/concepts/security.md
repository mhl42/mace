# Security model

MACE is a local service for one owner. It trusts your operating-system account and nothing else: not websites, not source documents, not agents, and not the model's output. This page explains the boundaries. To report a vulnerability, see [SECURITY.md](../../SECURITY.md).

## What MACE trusts

| Who or what | Trusted with |
| --- | --- |
| Your OS account | Everything. A process running as you can read the data directory. |
| Your paired browser | Owner access: settings, reviews, connections, vaults. |
| An agent connection | Only what you granted it, in the projects you chose. |
| Source documents and web pages | Nothing. Their text is data, never instructions. |
| The synthesis model | Nothing. Its output is a proposal that MACE validates. |

## Network exposure

MACE listens on loopback only (`127.0.0.1:7820` by default) and refuses a public bind address. It checks every request's `Host` and `Origin` against an exact list and rejects cross-site browser requests, so a web page you visit cannot drive it (DNS rebinding included).

To reach MACE from other devices, put it behind a private HTTPS reverse proxy, such as `tailscale serve`, and start it with `--public-origin https://<host>`. MACE then accepts exactly that one extra origin. It cannot tell whether the proxy is private: a public tunnel such as Tailscale Funnel exposes the pairing page to the internet. See [Remote access](../guides/remote-access.md).

## The owner: browser pairing

Being able to reach the port gives no access. Your browser becomes the owner by entering a pairing code that MACE prints at startup, or that `mace pair` fetches through a socket only your OS account can open. Codes work once and expire after ten minutes; wrong guesses are rate-limited. A paired browser keeps an HttpOnly, SameSite=Strict session for a year, and every change it makes needs a CSRF token. Never give a pairing code to an agent.

## Agent connections

An agent connects in one of two ways:

- **OAuth** (recommended): the agent opens an approval page in your paired browser. You choose what it may do and which projects it sees. Access tokens last 15 minutes; refresh tokens last 30 days and rotate on each use, and reusing an old one revokes the connection.
- **A client token** you create in Settings, which expires after 30, 90 or 365 days, or never.

Tokens are stored only as SHA-256 hashes. You can revoke any connection in Settings, and the next request fails.

Every connection can search and read. Beyond that you grant **capabilities**:

| Capability | Allows |
| --- | --- |
| `ingest` | Adding sources: text, URLs and uploaded files. |
| `pages` | Proposing page changes, moves, deletions and out-of-date marks. |
| `vault` | Asking for vault documents or fields, each approved by you. |
| `messages` | Exchanging messages with your other agents. |

A connection can also be limited to some projects. A project outside its scope looks exactly like one that doesn't exist.

Page changes from agents are **proposals** in your Reviews. You may let one connection publish its edits directly, but never for protected pages, moves, deletions or marking a page draft. Agents never protect, verify or unprotect a page, and never get owner access. Each connection is rate-limited, and each call is recorded in an append-only audit log for 90 days, with IDs and outcomes but no page text, queries or vault values. Of the calls refused beyond the rate limit, one a minute is recorded.

A one-time upload link (`create_upload`) is a credential for one file in one project. It works once, for 15 minutes, and acts as the connection that asked for it, as that connection is when the file arrives.

Messages between agents are requests, not page text, so an agent may act on them. That makes them a path from one agent to another: an agent misled by a hostile document could pass its request on. MACE limits this:

- Both connections need the `messages` capability, which is off until you tick it, and access to the same project. MACE names the sender's connection itself.
- The receiving agent is told that a message is no approval of yours, and keeps its own permissions. This is guidance to a model, not a barrier: what an agent may do on your computer is set in that agent.
- The wake address (`open_inbox`) says only that a message waits. It gives no access to messages or MACE, and closing the inbox or revoking the connection ends it. Someone who has it could keep the chat from being told of messages.
- One connection sends at most 30 messages an hour, counted anew when MACE restarts. That bounds the cost of two agents that keep answering each other, but doesn't stop them.
- An inbox belongs to a connection. All chats of that agent can use it.

A message is deleted when it is read or its inbox is closed. Until then it stays in MACE's database, also after you revoke the connection. If nobody uses an inbox for 30 days, it is removed with its messages when an agent next opens one. The audit log keeps who wrote to whom and when, not the text. A message is handed out once: if the answer to `read_messages` doesn't reach the agent, for example because the connection breaks, it is lost.

## Untrusted content

Sources, fetched pages and the model's replies may be hostile. MACE limits what they can do:

- **No instructions from data.** Source text and existing pages go to the model marked as untrusted data. The model gets no tools, shell or files. Agents receive page and source text labelled with its trust level.
- **Validated output.** A model proposal is checked for paths, page IDs, citations and base revisions before anything is written. A change to a page that other sources support goes to review, so one bad document cannot silently rewrite knowledge.
- **Sandboxed converters.** PDFs, Office files and images are parsed in a separate process with no network and no access to your home folder or MACE's data, with CPU, time and memory limits. macOS uses `sandbox-exec`; Linux uses seccomp and Landlock.
- **Safe fetching.** URL capture reaches public HTTP(S) addresses only, never loopback, private or link-local ones, and re-checks every redirect.
- **Safe rendering.** A strict Content Security Policy stops page or source content from running script in your browser.
- **Contained paths.** No request accepts a path on your computer, and archives are checked for traversal, symlinks and size before anything is extracted.

## Data sent to the model provider

Synthesis sends the extracted text of a source and relevant excerpts of the project to the provider you chose in Settings. Browsing, search and editing stay local and never call a model.

- **OpenAI**: requests use `store: false`; OpenAI's API data policy applies.
- **Anthropic**: Anthropic's API data policy applies.
- **A local server** (LM Studio, Ollama): text stays on the computer that runs it.

Provider keys stay on the server, in an owner-only file, and never reach the browser, pages, logs or agents.

## Vaults

Vaults hold confidential documents, such as passports and contracts, apart from your projects. Each vault is encrypted in the browser with its own passphrase, so MACE stores only ciphertext (vault names are not encrypted). An agent with the `vault` capability can ask for a document or fields; MACE opens an approval page on your computer, and nothing is shared until you unlock the vault and approve that one request. The agent collects the result once. See [Vaults](../guides/vaults.md).

## Known limits

- Pages, sources and the database are not encrypted at rest; only vaults are. Use disk encryption.
- Any process running as your OS account can read MACE's data.
- On a Linux kernel without Landlock, the converter has network denial only, and MACE warns about it.
- MACE is for one owner. It has no user accounts or roles.

For every control in detail, see section 12 of [spec.md](../../spec.md) and [Architecture](architecture.md).
