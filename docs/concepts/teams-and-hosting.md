# Teams and hosting (planned for v1)

This page describes the design for running MACE for a team, on your own server or hosted. **None of it is built yet**; a [trial](#what-the-trial-showed) of the riskiest parts has been run. MACE today is a local service for one owner, as [Architecture](architecture.md) and [Security](security.md) describe, and that setup stays supported.

## Two setups, one image

| | Personal | Server |
| --- | --- | --- |
| For | One person, one computer | A team, a company, or several organisations |
| Runs as | The normal install, or one container | Docker Compose: MACE, workers, Postgres, Keycloak, object storage |
| Pages and search | Markdown files and SQLite | Postgres |
| Captured files | The data directory | Object storage (S3-compatible) |
| Sign-in | Browser pairing | OpenID Connect through Keycloak |

Both setups come from one Docker image and one codebase. A hosted MACE is the server setup with several organisations in it.

```mermaid
flowchart LR
  B[Browser] --> P[HTTPS proxy]
  AG[Agents] -->|/mcp, OAuth| P
  P --> A[MACE app servers]
  P --> K[Keycloak]
  IDP[Company identity provider] -->|OIDC or SAML| K
  IDP -->|SCIM| A
  A --> PG[(Postgres)]
  A --> O[(Object storage)]
  W[MACE workers] --> PG
  W --> O
  W --> C[Isolated converter]
  W --> M[Model provider]
```

**App servers** serve the UI, the API and `/mcp`. They keep nothing on disk, so any of them can answer any request and one can be replaced without losing data.

**Workers** run from the same image and take ingestion jobs from a queue in Postgres. They convert files in a separate container with no network and no credentials.

There is no separate gateway, Redis or search server. Any of them can be added when measurements show a need.

## Storage

`Store` becomes an interface with two implementations: files with SQLite, and Postgres with object storage. The same tests run against both. The rest of MACE, including the page format, citations, reviews and MCP tools, doesn't know which one it uses.

On a server, Postgres is the source of truth for pages, history, reviews, permissions, jobs, the audit log and the search index. Publishing a change is one database transaction, so the server setup has no publication journal. Page revisions stay the SHA-256 of the exact bytes, and a stale revision is still a conflict. A lock per project, held in Postgres, replaces the in-process one.

Search on Postgres ranks with the same BM25 formula and field weights as SQLite, from a table of words per page. Postgres's built-in ranking gave clearly worse results in the trial. Page counts and word frequencies are taken per project, so one organisation's pages never affect another's ranking.

Workers serve every organisation, so they claim jobs through one narrow database function that returns only identifiers. A worker that loses its claim can't publish.

Every project can be exported as an OKF bundle from either setup and imported into the other.

## Organisations

Each project, page, source, job, connection and audit entry belongs to exactly one organisation. Two independent controls keep organisations apart:

1. MACE's permission check, on every operation.
2. Row-level security in Postgres. Each transaction sets its organisation, and a query without one returns nothing. The app's database user doesn't own the tables and can't bypass the policies.

The second control limits what a forgotten filter can do. It doesn't stop injected SQL, which could name another organisation itself, so every query stays parameterised and the permission check remains the first line. Foreign keys include the organisation, and a test fails when a table has no policy.

An organisation that needs full separation gets its own deployment of the same image.

Each organisation brings its own model provider key, encrypted with a key of its own. A shared server refuses local model URLs, because they could reach its internal network.

## People, teams and roles

**Organisation roles**

| Role | Can |
| --- | --- |
| Owner | Do everything, including deleting the organisation |
| Admin | Manage people, teams, sign-in and policies |
| Member | Use the projects they are given |
| Auditor | Read the audit log and settings, but no pages |

**Project roles**, given to a person or a team

| Role | Can |
| --- | --- |
| Viewer | Read and search |
| Contributor | Also add sources and propose changes |
| Editor | Also review and publish |
| Manager | Also manage access and project settings |

When someone has several roles in a project, the highest one counts. A project can require a second approval, and the person behind a proposal, directly or through an agent, can't approve it.

One function decides every request from `(principal, project, action)`. It covers pages, search, the graph, context packs, exports, jobs and links between projects, and it filters before anything is retrieved. A project you can't open looks exactly like one that doesn't exist.

Vaults stay personal in v1. Sharing one needs a new key design.

## Sign-in and provisioning

MACE speaks OpenID Connect to Keycloak, which handles email sign-in, second factors, and each company's own OIDC or SAML provider. An organisation can require single sign-on for its confirmed domains, after a successful test. A named owner keeps an emergency sign-in, and every use of it is recorded.

**MACE owns the list of people.** Members, teams and roles live in MACE's database under the same separation as everything else. Keycloak only signs people in. MACE checks on every request that a person is still active, because a token from Keycloak stays valid until it expires.

**Provisioning.** A company's directory, such as Microsoft Entra or Okta, can add and remove people and teams through SCIM. MACE serves it, with an address and a secret key for each organisation:

- the key works only for its own organisation, is stored as a hash, and can be replaced;
- switching a person off, or removing them, ends their sessions and stops their agents on the next request;
- a team can only contain people of its own organisation;
- without SCIM, an admin adds and removes people by hand, with the same effect.

The protocol comes from an open-source library, [scim2-server](https://github.com/python-scim/scim2-server) (Apache 2.0), and MACE supplies the storage. The library is young and has one main maintainer, so its version is pinned and MACE's own tests cover the behaviour above. The alternatives considered:

| Alternative | Why not |
| --- | --- |
| Keycloak's own SCIM | It covers a whole realm. In the trial, one organisation's connection could list another's people and switch them off. A [version per organisation](https://github.com/keycloak/keycloak/pull/55659) is proposed but not merged. |
| One Keycloak realm per organisation | A realm to create, configure and upgrade for each one, and MACE would still have to learn about every change |
| A [third-party Keycloak extension](https://github.com/Metatavu/keycloak-scim-server) | It supports organisations, but must follow each Keycloak version, and MACE would still have to learn about every change |
| [Ory Polis](https://github.com/ory/polis) | One more service to run |
| [Zitadel](https://zitadel.com/docs/guides/manage/user/scim2) instead of Keycloak | Its SCIM is in preview and doesn't support teams |

This choice is checked again before SCIM is built, in case Keycloak supports organisations by then.

## Agents

The MCP tools and their schemas stay the same, so existing clients and the plugin keep working. MACE remains the OAuth authorization server for agents, and Keycloak signs in the person who approves them.

- **Rights.** An agent's rights are the overlap of three things: its person's role, what that person granted, and the organisation's agent policy. They are worked out again on every call, so a changed role applies at once.
- **Address.** A server offers `/mcp`, where you choose the organisation when you approve, and `/o/<organisation>/mcp`, which fixes it.
- **Client registration.** MACE adds [Client ID Metadata Documents](https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization/client-registration) and keeps dynamic registration for older clients, although the MCP specification now deprecates it. Fetching a client's document follows the same rules as URL capture: public addresses only, with size and time limits.
- **Company-managed agents.** Where the client and identity provider support it, MACE accepts [enterprise-managed authorization](https://modelcontextprotocol.io/extensions/auth/enterprise-managed-authorization), so staff don't approve the same agent one by one. Their roles still apply.
- **Service agents** belong to the organisation instead of a person. They have their own project roles and tokens that expire.

## Running it

The first hosted version runs with Docker Compose on one server in the EU. Database changes are copied continuously to object storage in another location. One server means MACE is down while that server is replaced; a restore should lose a few minutes of changes at most.

Kubernetes, with a Helm chart and a standby database, comes when someone needs guaranteed uptime or one server is no longer enough. Because app servers keep nothing on disk, the same image moves over.

## What the trial showed

A trial on 2026-12-31 tested the riskiest parts with throwaway code, in Docker on one computer, except SCIM in MACE, which ran without Docker.

| Part | Result |
| --- | --- |
| Search | The same results in the same order as SQLite for 300 questions over 5,183 texts, and faster with 41,464 pages |
| Separate organisations | No attempt through the app's database user read or changed another organisation's data |
| Crashes | App servers and the database were killed while saving: no confirmed save was lost and no page was left half-written |
| File conversion | seccomp and Landlock kept working in a container with no network, no privileges and a read-only disk |
| Restore | A new server recovered everything up to 17 seconds before the loss, and one organisation could be restored alone |
| Sign-in | Keycloak sent people to their own company's provider by email domain, over OIDC and over SAML |
| Provisioning | Keycloak's SCIM doesn't separate organisations; scim2-server in MACE does |

The trial did not cover Intel servers, a hosted machine, object storage, languages other than English, a real company's identity provider or directory, or long-running load. Each needs a check before the part that depends on it is released.
