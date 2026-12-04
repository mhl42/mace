# Security policy

## Report a vulnerability

Report a vulnerability in private: open the **Security** tab of this repository and select **Report a vulnerability**. Do not open a public issue or pull request for a vulnerability.

Include the commit that you tested, the platform, the steps to reproduce the problem, and the effect.

## Supported versions

Only the latest commit on `main` gets security fixes. There are no maintained release branches.

## Scope

MACE is a local service for one owner. It binds only to a loopback address. [docs/architecture.md](docs/architecture.md) describes the trust boundaries.

Examples of problems that are in scope:

- Access to owner APIs without browser pairing, or a bypass of the pairing rate limit.
- An agent connection that reads or writes a project outside its project scope, or writes with a read-only grant.
- Disclosure of vault content or vault names to an agent without owner approval.
- An escape from the document converter sandbox, or network access from the converter.
- A request from the URL fetcher to a loopback, private, or link-local address.
- A path traversal or a write outside the data directory.
- Page or source content that runs script in the owner's browser.
- A weakness in the OAuth authorization server (PKCE, redirect binding, refresh rotation, token audience).

Known limits that are not vulnerabilities:

- A process that runs as the owner's operating system account can read the data directory.
- On a Linux kernel without Landlock, the converter runs with network denial only, and the service reports a warning.
- Wiki pages, sources, and the operational database are not encrypted at rest. Only vault content is.
