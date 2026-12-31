# Changelog

All notable changes to MACE are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and MACE uses [Semantic Versioning](https://semver.org/): before 1.0.0, a minor version may change behaviour and a patch version only fixes.

## [Unreleased]

### Added

- Messages between agents. Chats of different agents, such as Claude Code and Codex, can open an inbox in a project and send each other requests (`open_inbox`, `send_message`, `read_messages`, `close_inbox`). The new `mace-messages` plugin tells a chat about a message between two steps, after its task, or by starting a turn when it is idle. Off until you tick **Message your other agents** for a connection. See [Messages between agents](docs/guides/agent-messages.md).

## [0.5.7] - 2026-12-30

### Fixed

- Agents can give a web source an `id` for its footnotes, as the edit skill shows. MACE refused it, and said that the address was not a URL. An `id` that starts with `src-` must still be a stored source.
- A synthesis that cites a footnote label which may stand for different sources on your pages warns and waits for review, and a page it rewrites or moves keeps the source it lists for that label. Before, the source of the last page read replaced the others, and a new page that cited the label was published without review.

## [0.5.6] - 2026-12-23

### Added

- Claude Opus 5.6 and Claude Sonnet 5.6. Settings offers Opus 5.6 as the recommended Claude model and Sonnet 5.6 as the lower-cost one, in place of the 5.5 models. Both get the same request as before: high effort for synthesis, the refusal fallback, and budgets for their 1M-token window. A 5.5 model already chosen stays selected and keeps working. Claude Opus 5.6 needs 30-day data retention: an organization on zero data retention gets an HTTP 400 from Anthropic and should pick another model.

## [0.5.5] - 2026-12-23

### Changed

- The graph is easier to read and use. The best connected pages and the pages around a hovered or selected one show their titles, placed so that no label covers another or a page, and folder names sit beside their cluster in the folder's colour. Pages can be coloured by folder or by evidence, arrows show which way links go, unlinked pages can be hidden, and zoom-out, fit and zoom-in buttons sit beside the 2D / 3D switch. Double-click opens a page; Esc lets go of the selected one.

### Fixed

- Focus 1 and 2, and the filters, now frame the pages they leave instead of leaving them at the edge of the view, and a focus on a couple of pages no longer zooms right in on them.
- Hovering a page in 2D dims the rest and lights its links straight away; before, the drawing only caught up on the next move.
- The graph no longer logs Content Security Policy errors: the drawing libraries' own style tags are left out of the build, since the app's stylesheet already has their rules.
- Following a link to another project's screen no longer writes the screens on the way into the address. Opening a project's graph from the project list used to show the project's wiki address until the graph was open, so a reload or a copied link in that moment led to the wiki. The address now stays the one being opened and is set once its screen is shown.

## [0.5.4] - 2026-12-23

### Changed

- Agents no longer wait while MACE writes pages from a source. The ingest tools, the server's instructions, the Add a source prompt and the plugin's remember skill now say to report the queued job and carry on, and to check `get_job` only when the result is needed.
- The plugin's remember skill offers, once and in one line, to save a decision, fact or procedure the user settles, and says when it changes a page read from MACE. It sends nothing until the user says yes.

## [0.5.3] - 2026-12-23

### Changed

- PDF import uses pypdf 7.2.0, which adds limits against oversized or malformed PDFs (#84).

### Fixed

- Reorganise in parts no longer fails, after its model calls, when the parts together change more than 50 pages.
- Find connections keeps every model call within the input budget. With the local provider's default budget, a run failed.
- The upkeep schedule goes on after this computer's clock was wrong and far ahead. It stayed silent until that date.
- A page path too long for macOS is refused with a clear message on Python 3.11 to 3.13 too, not an internal error.

## [0.5.2] - 2026-12-22

### Security

- A connection that may publish directly can no longer mark an existing page draft without review: draft takes a page out of search and context.
- Notes that Find connections adds to a page (a correction, "possibly outdated", a scoped difference) link the other page as See also does, without naming its project, so connections scoped to the page's project do not learn it.
- Page titles and claims in those notes and in See also links can no longer start a link or an autolink.

### Fixed

- On the agent approval page, Allow access centres its label like Deny (#80).

## [0.5.1] - 2026-12-22

### Security

Fixes for advisory [GHSA-xgfh-cg95-5cr6](https://github.com/mhl42/mace/security/advisories/GHSA-xgfh-cg95-5cr6), reported by Mario Poneder. Upgrade from any earlier version.

- An accepted move or merge no longer drops a page's protection.
- Agents can no longer write MACE's own page bookkeeping or the out-of-date mark, which the review screen hid.
- An upload link is checked, including whether its connection is still allowed, before the file is read.
- Requests that could stall the service or a project for seconds to minutes are bounded or now run in linear time: evidence counts, partial page reads and `patch_page`, source URL checks, Find connections identifiers, the history diff and the Find evidence estimate.
- The activity log bounds what it stores, and records tool calls that fail unexpectedly.
- A connection scoped to some projects no longer learns about others through proposal titles, `recent_changes` cursors or Find connections conflicts. When a topic spans more than two projects, Find connections now makes one model call per pair of projects.
- A token refreshed without the `mace:vault` scope can no longer use the vault tools.
- Project names in the MCP instructions are single plain lines, labelled as data.
- Imported bundles with folders named `index.md` or `log.md`, or frontmatter nested more than 32 levels, are refused.
- A Reorganise part can no longer replace a page it was not shown.
- Source titles in Find evidence footnotes can no longer add links.

### Fixed

- `recent_changes` compares an ISO time as an instant, and refuses a `since` that is neither a cursor nor a time (#76).
- Cursors and revision numbers too large for SQLite are refused instead of failing (#77).

## [0.5.0] - 2026-12-21

### Added

- Agents can send a local file unchanged: `create_upload` returns a one-time link, and an HTTP PUT of the file to it queues the source (#72).

## [0.4.0] - 2026-12-21

### Added

- `patch_page` lets agents change one section of a page, and `read_page` can return just a section, a range of lines or an outline (#68).
- `recent_changes` shows agents what changed in a project since they last looked, and what waits for review (#69).
- Pages can be marked out of date with a reason and a replacement, by the owner or as an agent proposal; search and context point to the replacement (#70).

### Changed

- A conflict between projects asks which side is right and proposes a correction written by the model (#67).
- Deny and Allow are equal choices on the agent approval page (#66).

## [0.3.5] - 2026-12-20

### Changed

- Agents look in MACE only when a question is about the owner's saved records, not for general questions (#64).

## [0.3.4] - 2026-12-20

### Added

- A Claude Code and Codex plugin with skills to look up, remember, edit and review, and MCP instructions that name the projects (#61).

### Changed

- Cross-project connections show as a compact strip (#60).
- README update steps, and what agent write access does (#62).

## [0.3.3] - 2026-12-20

Includes 0.3.2, whose release build failed and was never published.

### Added

- Graph view of a project, in 2D and 3D, and connections and conflicts between projects (#47, #55).
- Find evidence: cite existing sources for uncited paragraphs, as a reviewed proposal (#46).
- Agent page changes become proposals; connections get capabilities, token expiry, an activity log and rate limits (#57).
- Clearer MCP tools with output schemas, new read tools and prompts (#54).
- Review badges on projects, and a pinned Knowledge index (#43).

### Changed

- Reorganising a large folder in parts is one review, and reviews show deleted pages (#44).
- Pull requests get a quick check; the merge queue tests every machine (#49).

### Fixed

- XBRL filings with Windows-1252 apostrophes are read (#42).
- Page counts include knowledge pages only, and the index is regenerated after a rescan (#45, #52).
- Find connections shows in the header, links to new projects open, and scheduled runs say why they skipped connections (#50, #51, #53, #56).

## [0.3.1] - 2026-12-20

### Added

- Scheduled upkeep: reorganise projects daily, weekly or monthly (#40).
- Wiki health tab, and restructuring large folders in parts (#36).
- Reviews screen and dropped-file uploads (#39).

### Changed

- Reorganise sorts pages into topic folders (#38).
- Duplicate checks say what they looked at (#37).

## [0.3.0] - 2026-12-20

### Added

- Improve the wiki by folder, with page snapshots and evidence flags for uncited content (#34).

### Changed

- The review diff reads like a pull request (#33).

## [0.2.1] - 2026-12-20

### Security

- Fixed the issues in advisory [GHSA-8phc-xqh5-553r](https://github.com/mhl42/mace/security/advisories/GHSA-8phc-xqh5-553r): the URL fetcher could reach loopback and link-local addresses, some writes stopped the service at every start, and some requests could freeze it (#29).

### Fixed

- OAuth errors are raised after the database context closes (#31).
- The page history delete statement uses plain placeholders (#32).

### Changed

- Frontend dependency updates (#30).

## [0.2.0] - 2026-12-19

### Added

- The owner can verify pages, and verification goes stale when content changes (#22, #26).
- Tags have one spelling, with counts, filters and merging (#20, #23).
- The header shows what MACE is working on and what waits for the owner (#21, #25).
- Synthesis can merge duplicate pages, and a reorganise job (#15).
- Reviews decide page by page like a pull request; sources can be synthesized again and rerun in batches (#24, #27).

### Changed

- Only the owner's own writing protects a page, and synthesis gets a map of the wiki (#14).
- Reviews are checked against the revisions the model worked from (#17).
- The Mostly Harmless design system, searchable dropdowns and dark mode; the page list is grouped by topic folder (#18, #19).
- The open project and page are kept in the address (#16).

## [0.1.1] - 2026-12-19

The first published release. It includes 0.1.0, which was tagged but not published.

### Added

- Local service with a browser workspace, projects stored as OKF Markdown, document and URL ingestion with model synthesis, and an MCP server with OAuth.
- Claude and local OpenAI-compatible servers (LM Studio, Ollama) as synthesis providers, besides OpenAI (#5).
- Running behind a trusted HTTPS reverse proxy with `--public-origin` (#4).
- Project scopes for agent connections, and bounded page history (#3).
- Installing from a release as the main way to install MACE (#13).

### Changed

- Synthesis budgets follow the selected model (#9).
- CI, release and dependency rules (#10, #11).

[Unreleased]: https://github.com/mhl42/mace/compare/v0.5.7...HEAD
[0.5.7]: https://github.com/mhl42/mace/releases/tag/v0.5.7
[0.5.6]: https://github.com/mhl42/mace/releases/tag/v0.5.6
[0.5.5]: https://github.com/mhl42/mace/releases/tag/v0.5.5
[0.5.4]: https://github.com/mhl42/mace/releases/tag/v0.5.4
[0.5.3]: https://github.com/mhl42/mace/releases/tag/v0.5.3
[0.5.2]: https://github.com/mhl42/mace/releases/tag/v0.5.2
[0.5.1]: https://github.com/mhl42/mace/releases/tag/v0.5.1
[0.5.0]: https://github.com/mhl42/mace/releases/tag/v0.5.0
[0.4.0]: https://github.com/mhl42/mace/releases/tag/v0.4.0
[0.3.5]: https://github.com/mhl42/mace/releases/tag/v0.3.5
[0.3.4]: https://github.com/mhl42/mace/releases/tag/v0.3.4
[0.3.3]: https://github.com/mhl42/mace/releases/tag/v0.3.3
[0.3.1]: https://github.com/mhl42/mace/releases/tag/v0.3.1
[0.3.0]: https://github.com/mhl42/mace/releases/tag/v0.3.0
[0.2.1]: https://github.com/mhl42/mace/releases/tag/v0.2.1
[0.2.0]: https://github.com/mhl42/mace/releases/tag/v0.2.0
[0.1.1]: https://github.com/mhl42/mace/releases/tag/v0.1.1
