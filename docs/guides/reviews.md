# Review changes and keep the wiki true

MACE never overwrites what you decided. Changes it can't publish on its own wait for you in **Reviews**; tools in **Wiki health** find and fix gaps, with the cost shown before anything runs. This guide covers both. How proposals and protection work is in [How MACE works](../concepts/how-it-works.md).

## What waits for review

The header shows a count of everything waiting for you, across projects. **Reviews** in a project lists:

- **From a source:** a synthesis that changes a page you protected, a page that rests on other sources, or a page that changed meanwhile.
- **From an agent:** page changes, moves, deletions and pages marked out of date, proposed through MCP.
- **Merge suggestions**, **Reorganise** and **Find evidence** proposals.
- **Connections** and **conflicts** between projects.

## Review a proposal

Open an item to see it like a pull request:

- **Notes and sources:** what the model or agent noted, warnings, contradictions and the sources used. For an agent's change, the **Reason given by the agent**.
- **Pages changed:** a diff per page, with **Preview** and **Edit**.

Decide each page with **Accept** or **Reject**, or edit it and then accept. A merge is one decision: the kept page and the pages merged into it go together. A page that links to a new page in the same proposal (such as a moved page's new ID) is accepted with it; such pages show "Goes with …".

The buttons at the bottom decide every page not yet decided: **Accept reviewed changes** or **Reject change set**, then **Accept the rest** or **Reject the rest** once you have decided some. Tick **Also mark accepted pages as verified** first to verify the accepted pages too.

The review finishes when every page has a decision. Then:

- A page accepted as written stays under automatic management.
- A page you edited before accepting becomes **protected**: later sources can only propose changes to it.
- A protected page stays protected, also when the proposal moves it or merges it into another page.

**Request changes** (on **Notes and sources**) sends the proposal back with your note. The model tries again with your note as guidance; that costs another model call, and the new proposal waits for you.

If a page changed after the proposal was written, for example because you accepted another proposal, accepting is disabled. Choose **Synthesize again** to have the model redo it against the current pages. Accepting can never undo a later change.

Each page has at most one pending change. A source that touches a page already in review waits ("Waiting for your review of …") and runs again after you decide.

### Agent proposals

Agents with the **pages** capability propose with `create_page`, `update_page`, `patch_page`, `propose_page_move`, `propose_page_delete` and `propose_page_deprecate`. Each appears as "Page change by *connection name*". In **Settings & agents** you can let one connection publish page changes directly; protected pages, moves, deletions and marking an existing page draft still wait for review. Agents cannot verify pages.

## Mark a page out of date

When a page is no longer current but worth keeping for history:

1. Open the page and choose **Mark as out of date** from its menu.
2. Optionally say **Why** and pick the page it is **Replaced by**.

The page shows a banner with the reason and a link to its replacement. Search and agent context leave it out by default and point to the replacement instead. **Mark as current again** on the banner undoes it. An agent's `propose_page_deprecate` arrives in **Reviews** like any proposal.

## Wiki health

**Wiki health** lists what needs attention, each with its fix. Every action shows an estimate (pages, model calls, tokens) first; choose **Start** to run it. You can pick another model for a run. Running batches appear at the top with progress and **Cancel**.

### Evidence

Counts pages that are supported, partly supported or unsupported by citations, by folder. **Find evidence…** on a folder, on a page, or **Find evidence in all folders…** looks in the project's own sources for the paragraphs that cite nothing. It only adds footnote citations: it never changes wording, moves or merges pages. The proposal waits in **Reviews**. Paragraphs that nothing backs, or that a source contradicts, stay listed, with **Mark as verified** beside them to vouch for a page as it is.

### Structure

**Reorganise…** on a folder, or **Reorganise all folders…**, rewrites each folder from its pages and their sources: merge duplicates, split mixed pages, rename, move into topic folders, unify format, add links. It adds no facts that the sources don't hold. Every proposal waits for review. To add only citations, use **Find evidence** instead.

### Duplicates

**Check for duplicates** compares every page's title and summary and suggests pages to merge (about two model calls). Agents can ask for the same with `suggest_merges`. **Review suggestions** opens the result.

### Failed sources and rebuilding

**Retry failed…** runs the failed jobs again. **Rebuild from all sources** runs every stored source through synthesis again, for example after changing the model.

### On a schedule

**Settings & agents → Scheduled upkeep** (off by default) runs **Reorganise all folders** daily, weekly or monthly, for all or selected projects, optionally with **Also check for duplicates** and **Also find connections and conflicts across projects**. A project with no changes since its last scheduled run, or with proposals still in review, is skipped. **Run now** runs it at once.

## Connections and conflicts across projects

Projects are separate until you connect them.

1. In each project that should take part, open **Wiki health → Connections & conflicts** and turn on **Connect with other projects**.
2. Choose **Find connections…**. After the estimate, MACE finds candidate page pairs locally and asks the model how they relate (same topic, part of, depends on, refines, contradicts). Only pages of connected projects are sent, and each model call sees the pages of two projects only.
3. Each connection waits in **Reviews**. Accept it, optionally adding a See also link to both pages, or reject it.

The same run compares claims about shared topics, one model call for each pair of projects a topic connects. A conflict shows what differs, both claims, their source dates, and asks **Which one is right?** MACE marks the side it would pick (the newer source, or the primary document) but applies nothing:

- **This one is right** proposes a correction to the other page, rewritten from the side you picked and citing it. Accept it in **Reviews** to resolve the conflict.
- **Both are right: they cover different situations** adds a note to both pages.
- **Not a real conflict: dismiss** closes it.

A page in a connected project shows its connections and open conflicts under **In other projects**.
