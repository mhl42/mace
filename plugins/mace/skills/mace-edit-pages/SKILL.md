---
name: mace-edit-pages
description: Change pages in the user's MACE knowledge base - correct or extend a page, add citations, create a page from existing sources, rename or move a page, mark one out of date, or delete one. Use when the user asks to update, fix, rewrite, reorganise, rename, move, retire or delete MACE pages.
---

# Propose page changes in MACE

Agents propose; the owner decides. Every page change you make waits in the owner's **Reviews** in MACE, unless the owner let this connection publish directly. Pages the owner protected always wait. Tell the user that their change is waiting for their review.

## Update a page

For a small change (a sentence, a paragraph, a section, a tag), send only the change with `patch_page`. Rewrite the whole page with `update_page` only when most of it changes.

1. `read_page` to get the Markdown and its `revision`. On a long page, read only what you need: `section` (heading text, or a path such as `Setup > Install`), `lines` (`40-80`), or `max_tokens`; `outline_only: true` gives just the headings with their lines. The `revision` is the whole page's, so it works for a patch either way.
2. Edit the Markdown. Keep the front matter (`type`, `title`, `tags`, `sources`, the `mace:` block) and every existing citation unless the change is about them.
   - Each claim you add needs a citation: a footnote `[^id]` whose `id` is listed under `sources`. A source is a stored source of the project (`list_sources`, `read_source`) or an http(s) URL. If the evidence is not in MACE yet, add it first with `ingest_text` (the `mace-remember` skill) and cite that source.
   - Reuse existing tags (`list_tags`): lowercase words with underscores, no `#`.
   - Link related pages with relative links, e.g. `[rollback](/concepts/rollback.md)`.
3. Send it with `expected_revision` set to that revision:
   - `patch_page` with `operations`, applied in order, all or none: `replace` (`old_text` → `text`; `count` when it occurs more than once), `insert_before` / `insert_after` a `section`, `append` / `prepend` (to a `section`, or the page), `replace_section` (keeps the heading), `set_front_matter` (`title`, `description`, `tags`, `status`, `type`, `sources`; `null` removes).
     - `PATCH_NO_MATCH`: `old_text` is not in the page; read it again. `PATCH_AMBIGUOUS`: give more surrounding text, set `count`, or name the section by its path. `SECTION_NOT_FOUND` lists the page's sections.
   - `update_page` with the whole new Markdown.
   - `REVISION_CONFLICT`: the page changed meanwhile. Read it again and redo the edit on the new text.
   - `PAGE_IN_REVIEW`: a change to this page already waits for the owner. Tell the user; do not queue another.
4. Poll `get_job` for the returned job: `needs_review` means it waits for the owner, `completed` means it was published.

## Create a page

Prefer `ingest_text` or `ingest_url`: MACE then stores the source and writes the page. Use `create_page` only for a page you synthesise from sources MACE already has. The ID goes under `concepts/`, optionally in folders (`concepts/companies/acme`), and the front matter needs `type`, `title` and `sources`:

```markdown
---
type: Concept
title: Deployment checks
tags: [operations]
sources:
  - id: release-guide
    resource: https://example.com/release-policy
---

# Deployment checks

Run staging checks before production.[^release-guide]

[^release-guide]: Release policy, deployment section.
```

## Move, rename, retire or delete

- `propose_page_move` with the new ID under `concepts/` and a `reason`. Links are redirected when the owner accepts.
- `propose_page_deprecate` with a `reason`, and `replaced_by` when a current page replaces it, for a page that was superseded: an old decision, price list or process. Prefer it to deleting: the page and its history stay, and search and `get_context` point to the replacement instead. Page text cannot set `status: deprecated`: this tool is how a page is marked.
- `propose_page_delete` with a `reason`, for a page that should never have existed. The owner sees which pages link to it.
- All three always wait for review. To merge duplicates, `suggest_merges` asks MACE to find them and propose merges.

## Do not

- Do not mark pages verified: only the owner verifies, and an edit to a verified page makes it stale until they verify it again.
- Do not drop content you were not asked to remove. Moving facts between pages is fine; losing them is not.
