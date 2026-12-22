# Pages

Every page in MACE is a Markdown file with YAML front matter, in the [Open Knowledge Format](https://okf.md) (OKF) v0.2. The files are the knowledge base: MACE's database only indexes them, so you can read, copy, edit and back up a project without MACE.

## Where pages live

```text
projects/<project-id>/wiki/
  index.md                      generated: every page with its title and description
  log.md                        generated: changes, newest first, with who made them
  concepts/                     knowledge pages
    deployment-process.md
    companies/
      index.md                  generated for each topic folder
      oak-security.md
  references/<source-id>/<hash>.md   the text of each captured source
  assets/<source-id>/<hash>.bin      the original bytes of each source
```

A page's ID is its path without `.md`, such as `concepts/companies/oak-security`. New pages always go under `concepts/`, optionally in topic folders. Each part of the path starts with a letter or digit and holds letters, digits, `.`, `_` or `-`. Pages that already exist elsewhere, from an import or an edit on disk, keep their IDs.

`index.md`, `log.md` and the folder indexes are generated; MACE rewrites them on every change. Source pages under `references/` never change once captured.

## Front matter

```markdown
---
type: Playbook
title: Deployment process
description: How this project prepares and releases changes.
tags: [operations, deployment]
status: stable
generated:
  by: mace/0.4.0
  at: '2026-12-21T10:00:00Z'
sources:
  - id: release-guide
    resource: /references/src-release/sha256-example.md
    title: Uploaded release guide
---

# Deployment process

The release checklist requires a staging check before production.[^release-guide]

See the [rollback procedure](/concepts/rollback-procedure.md).

[^release-guide]: Release guide, section 3.
```

| Field | Meaning |
| --- | --- |
| `type` | What kind of page it is: `Concept`, `Reference`, `Decision`, `Playbook`, or any other non-empty word. |
| `title`, `description` | Shown in listings, search results and the generated indexes. |
| `tags` | Up to 64 tags. MACE stores one spelling: lowercase, hyphens for spaces and underscores, no leading `#`, no duplicates. `Release Notes` becomes `release-notes`. |
| `status` | `stable` (the default), `draft`, or `deprecated`. See below. |
| `generated` | Which MACE version and when, for pages a model wrote. |
| `sources` | The evidence the page cites, each with an `id` used in footnotes. |
| `verified` | Your statement that the page is correct. See below. |
| `mace` | MACE's own bookkeeping: protection, out-of-date details, stable IDs. |

Unknown fields are kept as they are.

## Citations

Each claim cites its evidence with a footnote, `[^id]`, whose `id` is listed under `sources`. A source is either a captured source of the project (`/references/...`) or a URL.

MACE computes a **support** flag for every page:

- `supported`: every paragraph, list item, table row and quote cites a source.
- `partial`: some blocks cite nothing.
- `unsupported`: no block cites anything.

The app highlights uncited blocks, and **Find evidence** looks for sources that back them, as a reviewed proposal that only adds citations.

Pages you or an agent wrote without sources still count when the model revises them: MACE keeps a **snapshot** of the page as a source of its own, so the model preserves its facts. A snapshot records what a page said; it is never evidence.

## Links

Use ordinary Markdown links with paths from the project root, such as `/concepts/deployment-process.md`. MACE keeps a link graph from them, shows backlinks, and rewrites links when a page moves or is merged. A link to a page in another connected project uses `mace://<project-id>/<concept-id>`. `[[wikilinks]]` are not the stored syntax.

## Status

| Status | Meaning |
| --- | --- |
| `stable` | Current. Search and agent context include it. |
| `draft` | Not ready. Left out of search and context unless asked for. |
| `deprecated` | Out of date. Kept, with its history and links, and shown with a banner. |

To mark a page out of date, choose **Mark as out of date** in the app and give a reason and, optionally, the page that replaces it. MACE stores them under `mace.deprecated`. Search and `get_context` leave the page out and point agents to the replacement. An agent can propose the same with `propose_page_deprecate`; you review it. **Mark as current again** undoes it.

## Protection

A page you edit yourself is **protected**: synthesis can still propose changes to it, but only in Reviews, never directly. Accepting a proposal after changing it also protects the page. Accepting it unchanged, agent writes, and edits a connection publishes directly never set protection. A page that an accepted proposal moves keeps its protection, and a page that pages are merged into is protected when it or one of them was. You can return a page to automatic management at any time.

## Verification

**Mark as verified** records that you checked the page: who, when, and a fingerprint of its content, in its `verified` field. Any later change to the content makes it **stale** until you verify it again. Only you verify pages, in the browser; no agent can, and a `verified` field an agent writes is ignored. Verification is separate from protection: a verified page can still be updated by synthesis, which makes it stale.

## History

MACE keeps up to 50 earlier versions of each page (16 MiB at most) in its database, with who made each change: you, an agent connection, MACE itself, or an edit on disk. You can view, restore or delete them in the app. History is not part of exports.

## Editing files directly

You may edit the Markdown with any editor. MACE notices changes within about five seconds and reindexes them. An invalid file stays on disk, is left out of search, and is reported; MACE never overwrites it. Edits made on disk while MACE is writing the same page are kept aside for you to reconcile, because editors don't take MACE's locks.

For the exact rules, see sections 5 and 6 of [spec.md](../../spec.md).
