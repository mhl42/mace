"""Authoritative files, recoverable publication, and rebuildable SQLite retrieval."""

import base64
import copy
import difflib
import errno
import fcntl
import json
import logging
import os
import re
import sqlite3
import threading
import uuid
from contextlib import ExitStack, contextmanager
from datetime import datetime, timezone
from pathlib import Path

from . import audit, indexes, okf
from .errors import MaceError
from .limits import PAGE_REVISIONS, REVISION_BYTES
from .util import (
    atomic_write,
    check_layout,
    digest,
    dumps,
    exact_case,
    fsync_dir,
    link_text,
    new_page_path,
    now,
    page_link,
    page_path,
    paginate,
    safe_path,
    token_count,
)

log = logging.getLogger("mace.store")

LOG_ENTRIES = 1000
MAX_QUERY = 32000  # Characters. The largest context budget, which the query must fit in.
LOG_TRIMMED = "## Older entries\n\n- Earlier entries were removed to keep this log bounded.\n"
# Changes MACE makes on its own, such as tag normalization. Never the owner's writing.
SYSTEM = "mace:system"
MAX_FILTER_TAGS = 20
# recent_changes cursors: this prefix and a position among the revisions of one project.
CURSOR = "c"
# Spelling suggestions compare tag pairs; only the most used tags take part, to bound the work.
MAX_SPELLING_TAGS = 1000
# The graph view and get_graph answer with at most this many nodes, and look this many links out.
GRAPH_NODES = 5000
GRAPH_DEPTH = 3
# A history diff compares line by line only when each side has at most DIFF_LINES lines and the
# changed lines of the two sides (between their common start and end) form at most DIFF_PAIRS
# pairs. difflib takes quadratic time; beyond these, the diff shows the changed part as one block.
DIFF_LINES = 5000
DIFF_PAIRS = 1_000_000
# Frontmatter only MACE writes: which capture a page is, and that MACE generated it, from what.
SYSTEM_MACE_KEYS = ("source", "managed", "model", "source_hash")


def keep_system_metadata(meta, current):
    """No writer sets MACE's own provenance: it keeps the current page's values, or has none."""
    current = current or {}
    if "generated" in current:
        meta["generated"] = current["generated"]
    else:
        meta.pop("generated", None)
    was = current.get("mace") if isinstance(current.get("mace"), dict) else {}
    mace = meta.get("mace")
    if not isinstance(mace, dict):
        mace = meta["mace"] = {}
    for key in SYSTEM_MACE_KEYS:
        if key in was:
            mace[key] = was[key]
        else:
            mace.pop(key, None)
    if not mace:
        meta.pop("mace")
    return meta


def edit_distance(a, b, limit):
    """Levenshtein distance, or limit + 1 once it is certain to exceed limit."""
    if abs(len(a) - len(b)) > limit:
        return limit + 1
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        for j, cb in enumerate(b, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (ca != cb)))
        if min(current) > limit:
            return limit + 1
        previous = current
    return previous[-1]


def singular(tag):
    for plural, single in (("ies", "y"), ("sses", "ss"), ("ches", "ch"), ("shes", "sh"), ("xes", "x")):
        if tag.endswith(plural) and len(tag) > len(plural) + 1:
            return tag[: -len(plural)] + single
    if tag.endswith("s") and not tag.endswith("ss") and len(tag) > 3:
        return tag[:-1]
    return tag


def similar(a, b):
    """Why two normalized tags look like the same tag, or None."""
    if a.replace("-", "") == b.replace("-", ""):
        return "hyphen"
    if singular(a.replace("-", "")) == singular(b.replace("-", "")):
        return "plural"
    # Different numbers mean different things: 2024-q1 is not a misspelling of 2024-q2.
    if re.findall(r"\d+", a) != re.findall(r"\d+", b):
        return None
    shorter = min(len(a), len(b))
    limit = 2 if shorter >= 9 else 1 if shorter >= 5 else 0
    if limit and edit_distance(a, b, limit) <= limit:
        return "spelling"
    return None


def filter_tags(tag=None, tags=None):
    """The normalized tags a page must all carry, from the single and the repeated filter."""
    wanted = set(okf.normalize_tags(([tag] if tag else []) + list(tags or [])))
    if len(wanted) > MAX_FILTER_TAGS:
        raise MaceError("LIMIT_EXCEEDED", f"Filter by at most {MAX_FILTER_TAGS} tags.")
    return wanted


def trim_log(entries):
    """Keep the newest sections. Every publication rewrites and journals the complete log."""
    sections = [part for part in re.split(r"(?m)^(?=## )", entries) if part.strip()]
    recent = [part for part in sections if not part.startswith("## Older entries")]
    if len(recent) < LOG_ENTRIES and len(recent) == len(sections):
        return entries
    return "".join(recent[: LOG_ENTRIES - 1]).rstrip("\n") + "\n\n" + LOG_TRIMMED


def check_verification_filter(verification):
    if verification is not None and verification not in okf.VERIFICATION_STATES:
        raise MaceError("VALIDATION_ERROR", "verification must be verified, stale, or unverified.")


def check_support_filter(support):
    if support is not None and support not in okf.SUPPORT_STATES:
        raise MaceError("VALIDATION_ERROR", "support must be supported, partial, or unsupported.")


def knowledge_page(concept_id):
    """Whether an ID is a knowledge page: not a generated index or log, a source capture, or an asset."""
    return not okf.reserved(concept_id + ".md") and not concept_id.startswith(("references/", "assets/"))


def page_support(concept_id, body, snapshot_ids):
    """(support status, number of uncited blocks) of a knowledge page; (None, None) for other pages."""
    if not knowledge_page(concept_id):
        return None, None
    state, uncited = okf.support(body, snapshot_ids)
    return state, len(uncited)


SNAPSHOT_KIND = "page"


def snapshot_source_id(concept_id):
    """The source ID of a page's snapshots: one source per page, a version per page content."""
    return "src-" + digest(("page:" + concept_id).encode())[:24]


def source_kind(source):
    """What a captured source is: a page snapshot, a fetched URL, or a document (upload or text)."""
    if source.get("kind") == SNAPSHOT_KIND:
        return SNAPSHOT_KIND
    origin = source.get("origin")
    return "url" if isinstance(origin, str) and origin.startswith(("http://", "https://")) else "document"


def topic_folder(concept_id):
    """The top-level topic folder of a page under concepts/: concepts/<topic>, or concepts itself."""
    parts = concept_id.split("/")
    if len(parts) < 2 or parts[0] != "concepts":
        return None
    return "concepts" if len(parts) == 2 else "concepts/" + parts[1]


def query_words(query):
    """The words that a search uses: the first 30 different ones, in lower case.

    A repeated word adds nothing to the result, and the full-text index pays for each one.
    """
    return list(dict.fromkeys(word.lower() for word in re.findall(r"\w+", query, re.UNICODE)))[:30]


def excerpt(body, words):
    """About 40 words of a page around the first query word, in one pass over the text.

    The snippet function of FTS5 takes time that grows with the square of the matches in a
    page: two seconds for one page in which the words of the query occur 21,600 times.
    """
    # Match case-insensitively on the text itself: lower() can change the length of a string
    # ("\u0130" becomes two characters), so an index into body.lower() can point elsewhere in body.
    # Only the first 256 KiB are searched, which bounds the work for each result.
    match = re.compile("|".join(map(re.escape, words)), re.I).search(body, 0, 262144) if words else None
    start = match.start() if match else 0
    for _ in range(80):  # The match can begin inside a word. Go back to the start of that word.
        if not start or body[start - 1].isspace():
            break
        start -= 1
    lead = body[max(0, start - 200) : start].split()
    tail = body[start : start + 2000].split()
    before = lead[-5:]
    after = tail[: 40 - len(before)]
    begins = start > 200 or len(lead) > len(before)
    ends = len(tail) > len(after) or start + 2000 < len(body)
    return (chr(0x2026) if begins else "") + " ".join(before + after) + (chr(0x2026) if ends else "")


def _unified_range(start, stop):
    """A hunk range as difflib writes it: 1-based start, and the length unless it is 1."""
    length = stop - start
    if length == 1:
        return str(start + 1)
    return f"{start + 1 if length else start},{length}"


def revision_diff(old, new):
    """The unified diff from one page state to the next, and whether it was simplified.

    Small changes get difflib's diff. When a side is longer than DIFF_LINES lines, or the changed
    parts are too large to compare line by line in bounded time, the diff is one hunk that removes
    every line between the common start and end and adds the new ones, with three lines of
    context. It takes linear time; the lines it marks are a superset of those that changed.
    """
    a, b = old.splitlines(), new.splitlines()
    shortest = min(len(a), len(b))
    start = 0
    while start < shortest and a[start] == b[start]:
        start += 1
    end = 0
    while end < shortest - start and a[-1 - end] == b[-1 - end]:
        end += 1
    removed, added = a[start : len(a) - end], b[start : len(b) - end]
    if max(len(a), len(b)) <= DIFF_LINES and len(removed) * len(added) <= DIFF_PAIRS:
        return "\n".join(difflib.unified_diff(a, b, "before", "this revision", lineterm="")), False
    if not removed and not added:
        return "", False
    first = max(0, start - 3)
    after = min(end, 3)
    lines = [
        "--- before",
        "+++ this revision",
        f"@@ -{_unified_range(first, len(a) - end + after)} +{_unified_range(first, len(b) - end + after)} @@",
    ]
    lines += [" " + line for line in a[first:start]]
    lines += ["-" + line for line in removed]
    lines += ["+" + line for line in added]
    lines += [" " + line for line in a[len(a) - end : len(a) - end + after]]
    return "\n".join(lines), True


class Store:
    def __init__(self, data_dir: Path):
        self.root = data_dir.expanduser().resolve()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)
        self._process_lock = open(self.root / ".lock", "a+b")
        try:
            fcntl.flock(self._process_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self._process_lock.close()
            raise MaceError(
                "SERVICE_RUNNING", "Another MACE process owns this data directory.", 409
            ) from None
        self._locks = {}
        self._unavailable = set()
        self._file_stats = {}
        self._revalidated = set()  # Projects whose indexed pages were validated again since start.
        self._registry_lock = threading.RLock()
        self._db_lock = threading.RLock()
        self.db = sqlite3.connect(self.root / "state.sqlite", check_same_thread=False)
        os.chmod(self.root / "state.sqlite", 0o600)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA synchronous=FULL;
            CREATE TABLE IF NOT EXISTS pages (
                project TEXT, id TEXT, revision TEXT, markdown TEXT, metadata TEXT, body TEXT,
                links TEXT, diagnostic TEXT, verification TEXT, support TEXT, uncited INTEGER,
                PRIMARY KEY(project,id));
            CREATE VIRTUAL TABLE IF NOT EXISTS search USING fts5(project UNINDEXED, id UNINDEXED,
                title, tags, body, tokenize='unicode61');
            CREATE TABLE IF NOT EXISTS edges (project TEXT, source TEXT, target TEXT, PRIMARY KEY(project,source,target));
            CREATE INDEX IF NOT EXISTS edges_target ON edges(project,target);
            CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, project TEXT, state TEXT, data TEXT);
            CREATE TABLE IF NOT EXISTS batches (id TEXT PRIMARY KEY, project TEXT, data TEXT);
            CREATE TABLE IF NOT EXISTS clients (id TEXT PRIMARY KEY, label TEXT, hash TEXT UNIQUE,
                writable INTEGER, revoked INTEGER DEFAULT 0, created TEXT, projects TEXT);
            CREATE TABLE IF NOT EXISTS revisions (seq INTEGER PRIMARY KEY AUTOINCREMENT, project TEXT,
                id TEXT, revision TEXT, data BLOB, at TEXT, actor TEXT, message TEXT);
            CREATE INDEX IF NOT EXISTS revisions_page ON revisions(project,id,seq);
            CREATE TABLE IF NOT EXISTS browser_sessions (hash TEXT PRIMARY KEY, csrf TEXT, expires INTEGER);
            CREATE TABLE IF NOT EXISTS receipts (project TEXT, key TEXT, data TEXT,
                PRIMARY KEY(project,key));
            CREATE TABLE IF NOT EXISTS maintenance (project TEXT, name TEXT, at TEXT,
                PRIMARY KEY(project,name));
            CREATE TABLE IF NOT EXISTS schedule (id INTEGER PRIMARY KEY CHECK (id=1), data TEXT);
            CREATE TABLE IF NOT EXISTS participants (project TEXT PRIMARY KEY, since TEXT);
            CREATE TABLE IF NOT EXISTS xlinks (project TEXT, source TEXT, target_project TEXT, target TEXT,
                PRIMARY KEY(project,source,target_project,target));
            CREATE INDEX IF NOT EXISTS xlinks_target ON xlinks(target_project,target);
        """)
        if "projects" not in {row["name"] for row in self.db.execute("PRAGMA table_info(clients)")}:
            # Connections made before project scopes keep access to every project.
            self.db.execute("ALTER TABLE clients ADD COLUMN projects TEXT")
        if "capabilities" not in {row["name"] for row in self.db.execute("PRAGMA table_info(clients)")}:
            # Connections made before capabilities keep what they could do: a writable one adds sources
            # and writes pages (now as proposals). Vault requests were never recorded, so whether a
            # connection used the vault cannot be told: every existing connection keeps vault access.
            # New connections start without it. Existing tokens never expire, as before.
            self.db.execute("ALTER TABLE clients ADD COLUMN capabilities TEXT")
            self.db.execute("ALTER TABLE clients ADD COLUMN direct_publish INTEGER DEFAULT 0")
            self.db.execute("ALTER TABLE clients ADD COLUMN expires INTEGER")
            self.db.execute("ALTER TABLE clients ADD COLUMN last_used_at TEXT")
            self.db.execute(
                """UPDATE clients SET capabilities=CASE WHEN writable THEN '["ingest","pages","vault"]'
                ELSE '["vault"]' END"""
            )
        self.db.executescript(audit.SCHEMA)
        if "verification" not in {row["name"] for row in self.db.execute("PRAGMA table_info(pages)")}:
            # Derived from each page's Markdown, so listings need not load every body.
            self.db.execute("ALTER TABLE pages ADD COLUMN verification TEXT")
            for row in self.db.execute(
                "SELECT rowid,metadata,body FROM pages WHERE diagnostic IS NULL"
            ).fetchall():
                state = okf.verification(json.loads(row["metadata"]), row["body"])["status"]
                self.db.execute("UPDATE pages SET verification=? WHERE rowid=?", (state, row["rowid"]))
        if "support" not in {row["name"] for row in self.db.execute("PRAGMA table_info(pages)")}:
            # Derived from each page's body, like verification, so listings can filter on it.
            self.db.execute("ALTER TABLE pages ADD COLUMN support TEXT")
            self.db.execute("ALTER TABLE pages ADD COLUMN uncited INTEGER")
            snapshots = {}
            for row in self.db.execute(
                "SELECT rowid,project,id,body FROM pages WHERE diagnostic IS NULL"
            ).fetchall():
                if row["project"] not in snapshots:
                    snapshots[row["project"]] = self._snapshot_ids(self.db, row["project"])
                state, count = page_support(row["id"], row["body"], snapshots[row["project"]])
                self.db.execute(
                    "UPDATE pages SET support=?,uncited=? WHERE rowid=?", (state, count, row["rowid"])
                )
        if "position" not in {row["name"] for row in self.db.execute("PRAGMA table_info(revisions)")}:
            self._number_revisions(self.db)
        if self.db.execute("PRAGMA user_version").fetchone()[0] < 1:
            self.db.execute("DELETE FROM search")
            for row in self.db.execute("SELECT rowid,* FROM pages WHERE diagnostic IS NULL").fetchall():
                if not okf.reserved(row["id"] + ".md"):
                    meta = json.loads(row["metadata"])
                    self.db.execute(
                        "INSERT INTO search(rowid,project,id,title,tags,body) VALUES (?,?,?,?,?,?)",
                        (
                            row["rowid"],
                            row["project"],
                            row["id"],
                            meta.get("title", row["id"]),
                            " ".join(meta.get("tags", [])),
                            row["body"],
                        ),
                    )
            self.db.execute("PRAGMA user_version=1")
        if self.db.execute("PRAGMA user_version").fetchone()[0] < 2:
            self.db.execute("DELETE FROM edges")
            for row in self.db.execute(
                "SELECT project,id,links FROM pages WHERE diagnostic IS NULL"
            ).fetchall():
                self.db.executemany(
                    "INSERT OR IGNORE INTO edges VALUES (?,?,?)",
                    [(row["project"], row["id"], target) for target in json.loads(row["links"])],
                )
            self.db.execute("PRAGMA user_version=2")
        self.db.commit()
        migrate_receipts = self.db.execute("PRAGMA user_version").fetchone()[0] < 3
        (self.root / "projects").mkdir(exist_ok=True)
        for p in (self.root / "projects").iterdir():
            if p.is_dir() and not p.is_symlink():
                if migrate_receipts:
                    # Upgrade retry metadata without loading old page contents into active storage.
                    for path in (p / "history").glob("*.json"):
                        safe_path(p, path.relative_to(p).as_posix())
                        self._save_receipt(p.name, json.loads(path.read_text()))
                self.recover(p.name)
                if (p / "project.json").exists():
                    self.rescan(p.name)
        with self.sql() as db:
            db.execute("PRAGMA user_version=3")
            if db.execute("SELECT 1 FROM maintenance WHERE project='*' AND name='xlinks'").fetchone() is None:
                # Links to other projects, indexed from pages written before they were indexed.
                db.execute("DELETE FROM xlinks")
                for row in db.execute(
                    "SELECT project,id,body FROM pages WHERE diagnostic IS NULL AND id NOT GLOB 'references/*'"
                ).fetchall():
                    db.executemany(
                        "INSERT OR IGNORE INTO xlinks VALUES (?,?,?,?)",
                        [(row["project"], row["id"], tp, t) for tp, t in okf.cross_links(row["body"])],
                    )
                db.execute("INSERT INTO maintenance VALUES ('*','xlinks',?)", (now(),))
        for p in (self.root / "projects").iterdir():
            if p.is_dir() and not p.is_symlink() and (p / "project.json").exists():
                try:
                    self.normalize_existing_tags(p.name)
                except MaceError:
                    pass  # The project stays readable; the next start tries again.

    def close(self):
        # A cancelled asyncio watcher may still be finishing in a worker thread.
        with self._registry_lock:
            locks = list(self._locks.values())
        with ExitStack() as stack:
            for lock in locks:
                stack.enter_context(lock)
            with self._db_lock:
                self.db.close()
                self._process_lock.close()

    @contextmanager
    def sql(self):
        with self._db_lock, self.db:
            yield self.db

    def lock(self, project_id):
        self.project_dir(project_id)
        with self._registry_lock:
            return self._locks.setdefault(project_id, threading.RLock())

    def project_dir(self, project_id):
        try:
            if str(uuid.UUID(project_id)) != project_id:
                raise ValueError()
        except (ValueError, AttributeError):
            raise MaceError("PROJECT_NOT_FOUND", "Project not found.", 404) from None
        return safe_path(self.root / "projects", project_id)

    def project(self, project_id):
        with self.lock(project_id):
            if project_id in self._unavailable:
                raise MaceError(
                    "RECOVERY_REQUIRED",
                    "Publication was interrupted. Restart MACE to recover this project.",
                    503,
                )
            path = self.project_dir(project_id) / "project.json"
            if not path.exists():
                raise MaceError("PROJECT_NOT_FOUND", "Project not found.", 404)
            p = json.loads(path.read_text())
            with self.sql() as db:
                # Knowledge pages only: not sources, nor the index and log MACE generates.
                p["page_count"] = db.execute(
                    """SELECT count(*) FROM pages WHERE project=? AND diagnostic IS NULL
                    AND id NOT GLOB 'references/*' AND lower(id) NOT IN ('index','log')
                    AND lower(id) NOT GLOB '*/index' AND lower(id) NOT GLOB '*/log'""",
                    (project_id,),
                ).fetchone()[0]
                # Captured sources only: a page snapshot is MACE's record of a page, not a source.
                p["source_count"] = db.execute(
                    """SELECT count(DISTINCT json_extract(metadata, '$.mace.source.id')) FROM pages
                    WHERE project=? AND id GLOB 'references/*' AND diagnostic IS NULL
                    AND coalesce(json_extract(metadata, '$.mace.source.kind'), '') != ?""",
                    (project_id, SNAPSHOT_KIND),
                ).fetchone()[0]
                p["connected"] = (
                    db.execute("SELECT 1 FROM participants WHERE project=?", (project_id,)).fetchone()
                    is not None
                )
            return p

    def set_connected(self, project_id, connected):
        """Turn "Connect with other projects" on or off. Off hides the project's connections; it keeps them."""
        with self.lock(project_id):
            self.project(project_id)
            with self.sql() as db:
                if connected:
                    db.execute("INSERT OR IGNORE INTO participants VALUES (?,?)", (project_id, now()))
                else:
                    db.execute("DELETE FROM participants WHERE project=?", (project_id,))
            return self.project(project_id)

    def connected_projects(self):
        """IDs of the projects that connect with other projects, archived ones left out."""
        with self.sql() as db:
            ids = [r[0] for r in db.execute("SELECT project FROM participants ORDER BY project")]
        return [i for i in ids if (summary := self.project_summary(i)) and not summary["archived"]]

    def redirect_cross_links(self, project_id, redirects):
        """Rewrite mace:// links to moved or retired pages of `project_id`, in every project.

        Call it without holding a project lock: it takes the lock of each project it rewrites.
        """
        if not redirects:
            return
        marks = ",".join("?" * len(redirects))
        with self.sql() as db:
            rows = db.execute(
                f"SELECT DISTINCT project,source FROM xlinks WHERE target_project=? AND target IN ({marks})",
                (project_id, *redirects),
            ).fetchall()
        by_project = {}
        for row in rows:
            by_project.setdefault(row["project"], []).append(row["source"])
        for other, sources in by_project.items():
            try:
                with self.lock(other):
                    pages, bases = {}, {}
                    with self.sql() as db:
                        found = db.execute(
                            f"SELECT id,markdown,revision FROM pages WHERE project=? AND diagnostic IS NULL "
                            f"AND id IN ({','.join('?' * len(sources))})",
                            (other, *sources),
                        ).fetchall()
                    for row in found:
                        try:
                            meta, body = okf.parse(row["markdown"], row["id"] + ".md")
                        except MaceError:
                            continue
                        changed = okf.redirect_cross(body, project_id, redirects)
                        if changed != body:
                            okf.relinked(meta, body, meta, changed)
                            pages[row["id"]], bases[row["id"]] = okf.render(meta, changed), row["revision"]
                    if pages:
                        self.publish(
                            other, pages, bases, SYSTEM, "Redirect links to pages of another project"
                        )
            except MaceError:
                continue  # An archived or unavailable project keeps its links; readers show them as outside.

    def project_summary(self, project_id):
        """A project's ID, name and archived flag from project.json alone, or None if it is gone.

        Cheap enough to call on every poll: no page counts and no project lock.
        """
        try:
            path = self.project_dir(project_id) / "project.json"
            p = json.loads(path.read_text())
        except (MaceError, OSError, ValueError):
            return None
        return {"id": p["id"], "name": p["name"], "archived": bool(p.get("archived"))}

    def projects(self, cursor=None, limit=100, only=None):
        with self._registry_lock:
            ids = [
                p.name
                for p in (self.root / "projects").iterdir()
                if (p / "project.json").is_file() and not p.is_symlink() and (only is None or p.name in only)
            ]
        items = [self.project(i) for i in ids]
        return paginate(sorted(items, key=lambda p: (p["name"].lower(), p["id"])), cursor, limit)

    def create_project(self, name, description=""):
        name = name.strip()
        if not name or len(name) > 120 or len(description) > 2000:
            raise MaceError(
                "VALIDATION_ERROR",
                "Provide a project name (1–120 characters) and description up to 2000 characters.",
            )
        project_id = str(uuid.uuid4())
        p = {
            "id": project_id,
            "name": name,
            "description": description,
            "archived": False,
            "created_at": now(),
            "updated_at": now(),
            "revision": str(uuid.uuid4()),
        }
        # Encode before the first directory exists: a name that is not Unicode text fails here.
        changes = {
            "project.json": dumps(p).encode(),
            "wiki/index.md": b'---\nokf_version: "0.2"\n---\n\n# Knowledge index\n\nNo pages yet.\n',
            "wiki/log.md": b"# Change log\n",
        }
        root = self.project_dir(project_id)
        with self.lock(project_id):
            for d in ("wiki", "journal", "staging"):
                (root / d).mkdir(parents=True, mode=0o700, exist_ok=True)
            self._transaction(project_id, changes, "human:owner", "Create project")
        return self.project(project_id)

    def ensure_writable(self, project_id):
        if self.project(project_id)["archived"]:
            raise MaceError("FORBIDDEN", "Archived projects are read-only. Unarchive first.", 403)

    def update_project(self, project_id, name=None, description=None, archived=None):
        with self.lock(project_id):
            p = self.project(project_id)
            p.pop("page_count", None)
            p.pop("source_count", None)
            p.pop("connected", None)
            if name is not None:
                if not name.strip() or len(name) > 120:
                    raise MaceError("VALIDATION_ERROR", "Name must contain 1–120 characters.")
                p["name"] = name.strip()
            if description is not None:
                if len(description) > 2000:
                    raise MaceError("VALIDATION_ERROR", "Description is too long.")
                p["description"] = description
            if archived is not None:
                p["archived"] = archived
            p.update(updated_at=now(), revision=str(uuid.uuid4()))
            self._transaction(
                project_id, {"project.json": dumps(p).encode()}, "human:owner", "Update project"
            )
            if not p["archived"]:
                # An archived project skipped the tag normalization at startup.
                self.normalize_existing_tags(project_id)
            return self.project(project_id)

    def normalize_existing_tags(self, project_id):
        """Normalize the tags of pages written before tags were normalized, once per project.

        Every later write is normalized by publish. This is one logged change by MACE itself:
        it keeps each page's protection as it is, since it is not the owner's own writing.
        """
        with self.lock(project_id):
            with self.sql() as db:
                if db.execute(
                    "SELECT 1 FROM maintenance WHERE project=? AND name='normalize-tags'", (project_id,)
                ).fetchone():
                    return []
            if self.project(project_id)["archived"]:
                return []
            pages, bases = {}, {}
            for row in self._rows(project_id):
                if okf.reserved(row["id"] + ".md"):
                    continue
                try:
                    normalized = okf.normalize_page(row["markdown"], row["id"] + ".md")
                except MaceError:
                    # A page that no longer passes validation keeps its text. One page must not
                    # stop this for the project at every start; its next write normalizes it.
                    continue
                if normalized != row["markdown"]:
                    pages[row["id"]], bases[row["id"]] = normalized, row["revision"]
            if pages:
                self.publish(project_id, pages, bases, SYSTEM, "Normalize tags")
            with self.sql() as db:
                db.execute(
                    "INSERT OR IGNORE INTO maintenance VALUES (?,?,?)", (project_id, "normalize-tags", now())
                )
            return sorted(pages)

    def _apply(self, root, record):
        for rel, encoded in record["after"].items():
            path = safe_path(root, rel)
            current = base64.b64encode(path.read_bytes()).decode() if path.exists() else None
            expected = record.get("before", {}).get(rel)
            if current not in (expected, encoded) and rel.startswith("wiki/"):
                conflict = root / "staging" / "external-conflicts" / record["id"] / rel[5:]
                if current is not None:
                    atomic_write(conflict, base64.b64decode(current))
            if encoded is None:
                path.unlink(missing_ok=True)
                fsync_dir(path.parent)
            else:
                atomic_write(path, base64.b64decode(encoded, validate=True))

    def _transaction(self, project_id, changes, actor, message, key=None, request_hash=None):
        root = self.project_dir(project_id)
        check_layout(root, changes)
        txid = str(uuid.uuid4())
        before = {}
        for rel in changes:
            path = safe_path(root, rel)
            exact_case(root, rel)
            before[rel] = base64.b64encode(path.read_bytes()).decode() if path.exists() else None
        record = {
            "id": txid,
            "at": now(),
            "actor": actor,
            "message": message,
            "key": key,
            "request_hash": request_hash,
            "before": before,
            "after": {p: base64.b64encode(v).decode() if v is not None else None for p, v in changes.items()},
        }
        journal = root / "journal" / (txid + ".json")
        atomic_write(journal, dumps(record).encode())  # commit point: recovery always finishes this record
        try:
            self._apply(root, record)
            self._save_receipt(project_id, record)
            self._index_changes(project_id, changes, actor, message, record["at"])
            journal.unlink()
            fsync_dir(journal.parent)
        except BaseException:
            self._unavailable.add(project_id)
            raise
        return txid

    def recover(self, project_id):
        root = self.project_dir(project_id)
        for journal in sorted((root / "journal").glob("*.json")):
            try:
                record = json.loads(journal.read_text())
                self._apply(root, record)
                self._save_receipt(project_id, record)
                self._index_changes(
                    project_id,
                    {
                        rel: base64.b64decode(encoded, validate=True) if encoded is not None else None
                        for rel, encoded in record["after"].items()
                    },
                    record.get("actor"),
                    record.get("message"),
                    record.get("at"),
                )
            except Exception as exc:
                # Storage is unavailable: keep the journal and try again on the next start. A
                # path that the filesystem can never hold (a file where a folder must be, a
                # name that is too long) is not such an error.
                impossible = (FileExistsError, NotADirectoryError, IsADirectoryError)
                # EINVAL is left out: SMB, FUSE and other network file systems also answer it
                # for a directory fsync, and a journal that can still finish must not be dropped.
                refused_name = (errno.ENAMETOOLONG, errno.EILSEQ)
                if (
                    isinstance(exc, OSError)
                    and not isinstance(exc, impossible)
                    and exc.errno not in refused_name
                ):
                    raise
                # A record that can never replay must not stop the service. Keep it for
                # inspection; the startup rescan indexes the files that are on disk.
                os.replace(journal, journal.with_suffix(".failed"))
                fsync_dir(journal.parent)
                continue
            journal.unlink()
            fsync_dir(journal.parent)

    @staticmethod
    def _number_revisions(db):
        """Give each revision its position in its project: 1, 2, 3 in the order they were made.

        recent_changes hands positions out as cursors. seq counts the revisions of every project
        together, so it would tell a connection how much the owner writes in projects it cannot
        see. revision_positions keeps the last position of each project, so a position is never
        given twice, also after the newest revisions are pruned."""
        db.execute("ALTER TABLE revisions ADD COLUMN position INTEGER")
        db.execute(
            "CREATE TABLE IF NOT EXISTS revision_positions (project TEXT PRIMARY KEY, last INTEGER NOT NULL)"
        )
        db.execute(
            """UPDATE revisions SET position=(SELECT n FROM
            (SELECT seq AS s, row_number() OVER (PARTITION BY project ORDER BY seq) AS n FROM revisions)
            WHERE s=revisions.seq)"""
        )
        db.execute(
            """INSERT OR REPLACE INTO revision_positions(project,last)
            SELECT project, max(position) FROM revisions GROUP BY project"""
        )
        db.execute("CREATE INDEX IF NOT EXISTS revisions_position ON revisions(project,position)")

    def _record_revision(self, db, project_id, cid, old, data, actor, message, at):
        """Append one page state to the bounded history.

        This runs with the index update, after the commit point and during recovery,
        so it must not raise for page content and must tolerate a replay.
        """
        if okf.reserved(cid + ".md") or cid.startswith(("references/", "assets/")):
            return  # Generated pages are rebuilt, and source captures are immutable versions.
        last = db.execute(
            "SELECT revision FROM revisions WHERE project=? AND id=? ORDER BY seq DESC LIMIT 1",
            (project_id, cid),
        ).fetchone()
        known = last["revision"] if last else (old["revision"] if old else None)
        new = digest(data) if data is not None else None
        if new == known and (last or old or data is None):
            return
        rows = []
        if last is None and old is not None:
            # A page from before the history existed: keep the state that this change replaces.
            before = old["markdown"].encode()
            if digest(before) == old["revision"]:
                rows.append((old["revision"], before, "unknown", "Content before history started"))
        # A file that is too large to be a valid page is recorded without its bytes.
        stored = data if data is None or len(data) <= okf.MAX_PAGE_BYTES else None
        rows.append((new, stored, actor or "unknown", message or ""))
        for revision, blob, who, why in rows:
            position = db.execute(
                """INSERT INTO revision_positions(project,last) VALUES (?,1)
                ON CONFLICT(project) DO UPDATE SET last=last+1 RETURNING last""",
                (project_id,),
            ).fetchone()[0]
            db.execute(
                """INSERT INTO revisions(project,id,revision,data,at,actor,message,position)
                VALUES (?,?,?,?,?,?,?,?)""",
                (project_id, cid, revision, blob, at or now(), who, why, position),
            )
        total = 0
        for count, row in enumerate(
            db.execute(
                "SELECT seq,length(data) AS size FROM revisions WHERE project=? AND id=? ORDER BY seq DESC",
                (project_id, cid),
            ).fetchall()
        ):
            total += row["size"] or 0
            if count and (count >= PAGE_REVISIONS or total > REVISION_BYTES):
                db.execute(
                    "DELETE FROM revisions WHERE project=? AND id=? AND seq<=?",
                    (project_id, cid, row["seq"]),
                )
                break

    @staticmethod
    def _snapshot_ids(db, project_id):
        """IDs of the project's page-snapshot sources, as indexed."""
        return {
            row[0]
            for row in db.execute(
                """SELECT DISTINCT json_extract(metadata,'$.mace.source.id') FROM pages
                WHERE project=? AND id GLOB 'references/*' AND diagnostic IS NULL
                AND json_extract(metadata,'$.mace.source.kind')=?""",
                (project_id, SNAPSHOT_KIND),
            )
            if row[0]
        }

    @staticmethod
    def _changed_snapshot_ids(changes):
        """Snapshot source IDs among the reference pages a change writes."""
        found = set()
        for rel, data in changes.items():
            if data is None or not rel.startswith("wiki/references/") or not rel.endswith(".md"):
                continue
            try:
                source = okf.parse(data.decode("utf-8"), rel[5:])[0].get("mace", {}).get("source")
            except Exception:
                continue  # Indexing reports the problem; it must never raise here.
            if isinstance(source, dict) and source.get("kind") == SNAPSHOT_KIND and source.get("id"):
                found.add(str(source["id"]))
        return found

    def _index_changes(self, project_id, changes, actor=None, message=None, at=None):
        with self.sql() as db:
            known_snapshots = self._snapshot_ids(db, project_id)
            new_snapshots = self._changed_snapshot_ids(changes) - known_snapshots
            snapshots = known_snapshots | new_snapshots
            for rel, data in changes.items():
                if not rel.startswith("wiki/") or not rel.endswith(".md"):
                    continue
                cid = rel[5:-3]
                db.execute("DELETE FROM edges WHERE project=? AND source=?", (project_id, cid))
                db.execute("DELETE FROM xlinks WHERE project=? AND source=?", (project_id, cid))
                old_row = db.execute(
                    "SELECT rowid,revision,markdown FROM pages WHERE project=? AND id=?", (project_id, cid)
                ).fetchone()
                self._record_revision(db, project_id, cid, old_row, data, actor, message, at)
                if old_row:
                    db.execute("DELETE FROM search WHERE rowid=?", (old_row["rowid"],))
                    db.execute("DELETE FROM pages WHERE rowid=?", (old_row["rowid"],))
                if data is None:
                    continue
                markdown, meta, body, links, diagnostic = "", {}, "", [], None
                try:
                    markdown = data.decode("utf-8")
                    meta, body = okf.parse(markdown, cid + ".md")
                    links = okf.links(cid + ".md", body, meta)
                    encoded_meta, encoded_links = dumps(meta), dumps(links)
                except MaceError as exc:
                    diagnostic = exc.message
                except (UnicodeError, RecursionError):
                    diagnostic = "Invalid UTF-8 or deeply nested metadata."
                except Exception:
                    # This runs after the commit point and during recovery. It must
                    # never raise for page content, or the journal cannot be replayed.
                    diagnostic = "Page could not be indexed. Check its metadata and links."
                if diagnostic is not None:
                    meta, body, links, encoded_meta, encoded_links = {}, "", [], "{}", "[]"
                    state, count = None, None
                else:
                    try:
                        state, count = page_support(cid, body, snapshots)
                    except Exception:
                        state, count = None, None  # Never raise after the commit point.
                inserted = db.execute(
                    "INSERT INTO pages(project,id,revision,markdown,metadata,body,links,diagnostic,verification,"
                    "support,uncited) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        project_id,
                        cid,
                        digest(data),
                        markdown,
                        encoded_meta,
                        body,
                        encoded_links,
                        diagnostic,
                        None if diagnostic is not None else okf.verification(meta, body)["status"],
                        state,
                        count,
                    ),
                )
                if diagnostic is None:
                    db.executemany(
                        "INSERT INTO edges VALUES (?,?,?)", [(project_id, cid, target) for target in links]
                    )
                    if not cid.startswith("references/"):
                        try:
                            crossing = okf.cross_links(body)
                        except Exception:
                            crossing = []  # Never raise after the commit point.
                        db.executemany(
                            "INSERT OR IGNORE INTO xlinks VALUES (?,?,?,?)",
                            [(project_id, cid, tp, t) for tp, t in crossing],
                        )
                if diagnostic is None and not okf.reserved(cid + ".md"):
                    db.execute(
                        "INSERT INTO search(rowid,project,id,title,tags,body) VALUES (?,?,?,?,?,?)",
                        (
                            inserted.lastrowid,
                            project_id,
                            cid,
                            meta.get("title", cid),
                            " ".join(meta.get("tags", [])),
                            body,
                        ),
                    )
            if new_snapshots:
                # A page that cited one of these sources before it was known as a snapshot counted it
                # as evidence: count it again.
                for row in db.execute(
                    "SELECT rowid,id,body FROM pages WHERE project=? AND diagnostic IS NULL", (project_id,)
                ).fetchall():
                    if not any(sid in row["body"] for sid in new_snapshots):
                        continue
                    state, count = page_support(row["id"], row["body"], snapshots)
                    db.execute(
                        "UPDATE pages SET support=?,uncited=? WHERE rowid=?", (state, count, row["rowid"])
                    )

    def rescan(self, project_id):
        with self.lock(project_id):
            root = self.project_dir(project_id)
            self.project(project_id)
            with self.sql() as db:
                previous = {
                    r["id"]: dict(r) for r in db.execute("SELECT * FROM pages WHERE project=?", (project_id,))
                }
            changes = {}
            for path in (root / "wiki").rglob("*.md"):
                rel = path.relative_to(root / "wiki").as_posix()
                try:
                    rel.encode()
                except UnicodeEncodeError:
                    continue  # A file name that is not UTF-8 cannot be a concept ID.
                safe_path(root / "wiki", rel)
                if not path.is_file():
                    continue  # A folder named like a page.
                old = previous.pop(rel[:-3], None)
                stat = path.stat()
                signature = (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino)
                cache_key = (project_id, rel)
                # A page indexed before a validation rule existed is validated again: one in a folder
                # named like a generated file, or, once per project, one nested beyond the limit.
                outdated = (
                    old is not None
                    and old["diagnostic"] is None
                    and (
                        okf.generated_folder(rel) is not None
                        or (
                            project_id not in self._revalidated
                            and okf.json_depth(old["metadata"]) > okf.MAX_FRONTMATTER_DEPTH
                        )
                    )
                )
                if old is not None and self._file_stats.get(cache_key) == signature and not outdated:
                    continue
                data = path.read_bytes()
                self._file_stats[cache_key] = signature
                if old is None or old["revision"] != digest(data) or outdated:
                    changes["wiki/" + rel] = data
            self._revalidated.add(project_id)
            for cid in previous:
                self._file_stats.pop((project_id, cid + ".md"), None)
                changes["wiki/" + cid + ".md"] = None
            if changes:
                # Observe only: never rewrite an external file, including an invalid one.
                self._index_changes(project_id, changes, "external:filesystem", "External change observed")
                # The generated indexes are MACE's own: bring them in line with the pages as they are now.
                generated = {
                    rel: data
                    for rel, data in self._index_files(project_id, root, {}).items()
                    if data is None or not (root / rel).is_file() or (root / rel).read_bytes() != data
                }
                for rel, data in generated.items():
                    if data is None:
                        (root / rel).unlink(missing_ok=True)
                    else:
                        atomic_write(root / rel, data)
                if generated:
                    self._index_changes(project_id, generated, "system:mace", "Indexes regenerated")
                p = json.loads((root / "project.json").read_text())
                p.update(revision=str(uuid.uuid4()), updated_at=now())
                atomic_write(root / "project.json", dumps(p).encode())
            return self.diagnostics(project_id)

    def diagnostics(self, project_id):
        with self.sql() as db:
            items = [
                dict(row)
                for row in db.execute(
                    "SELECT id,diagnostic FROM pages WHERE project=? AND diagnostic IS NOT NULL",
                    (project_id,),
                )
            ]
        for path in sorted((self.project_dir(project_id) / "journal").glob("*.failed")):
            items.append(
                {
                    "id": path.name,
                    "diagnostic": "An interrupted publication could not be replayed. Its record is kept at journal/"
                    + path.name
                    + ". Check the affected pages, then remove this file.",
                }
            )
        conflicts = self.project_dir(project_id) / "staging/external-conflicts"
        for path in conflicts.rglob("*"):
            if path.is_file() and not path.is_symlink():
                relative = path.relative_to(self.project_dir(project_id)).as_posix()
                items.append(
                    {
                        "id": path.name,
                        "diagnostic": "Concurrent external edit preserved at "
                        + relative
                        + ". Reconcile this copy before removing it.",
                    }
                )
        return {"project_id": project_id, "items": items}

    def _rows(self, project_id):
        self.project(project_id)
        with self.sql() as db:
            return [
                dict(r)
                for r in db.execute(
                    "SELECT * FROM pages WHERE project=? AND diagnostic IS NULL ORDER BY id", (project_id,)
                )
            ]

    def _summary(self, r):
        # A page from an earlier version can hold NaN or infinity. Readers get strict JSON, so
        # these values leave as the strings "NaN" and "Infinity".
        m = json.loads(r["metadata"], parse_constant=str)
        return {
            "project_id": r["project"],
            "concept_id": r["id"],
            "revision": r["revision"],
            "title": m.get("title", r["id"].split("/")[-1]),
            "type": m.get("type", "Index"),
            "description": m.get("description", ""),
            "tags": m.get("tags", []),
            "protected": m.get("mace", {}).get("protected", False),
            "status": m.get("status", "stable"),
            "replaced_by": (okf.deprecation(m) or {}).get("replaced_by"),
            "verification": r["verification"] or "unverified",
            "support": r["support"],
            "uncited_blocks": r["uncited"],
        }

    def pages(
        self,
        project_id,
        cursor=None,
        limit=100,
        path="",
        type=None,
        tag=None,
        tags=None,
        verification=None,
        support=None,
    ):
        wanted = filter_tags(tag, tags)
        check_verification_filter(verification)
        check_support_filter(support)
        with self.lock(project_id):
            self.project(project_id)
            with self.sql() as db:
                # Summaries need metadata only. Do not load every page body for a listing.
                rows = db.execute(
                    "SELECT project,id,revision,metadata,verification,support,uncited FROM pages WHERE project=? AND diagnostic IS NULL ORDER BY id",
                    (project_id,),
                ).fetchall()
            items = [self._summary(r) for r in rows]
            items = [
                i
                for i in items
                if i["concept_id"].startswith(path)
                and (not type or i["type"] == type)
                and wanted <= set(okf.normalize_tags(i["tags"]))
                and (not verification or i["verification"] == verification)
                and (not support or i["support"] == support)
            ]
            return {"project_id": project_id, **paginate(items, cursor, limit)}

    def _tag_rows(self, project_id):
        """(concept ID, revision, metadata) for every page that can carry tags."""
        self.project(project_id)
        with self.sql() as db:
            rows = db.execute(
                "SELECT id,revision,metadata FROM pages WHERE project=? AND diagnostic IS NULL ORDER BY id",
                (project_id,),
            ).fetchall()
        return [
            (r["id"], r["revision"], json.loads(r["metadata"]))
            for r in rows
            if not okf.reserved(r["id"] + ".md")
        ]

    def tags(self, project_id):
        """The project's tags and page types, each with its page count, most used first."""
        with self.lock(project_id):
            tags, types = {}, {}
            for _, _, meta in self._tag_rows(project_id):
                for tag in okf.normalize_tags(meta.get("tags", [])):
                    tags[tag] = tags.get(tag, 0) + 1
                types[meta["type"]] = types.get(meta["type"], 0) + 1

            def counted(counts):
                return [
                    {"name": name, "count": count}
                    for name, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
                ]

            return {"project_id": project_id, "tags": counted(tags), "types": counted(types)}

    def similar_tags(self, project_id):
        """Groups of tags that look like one tag spelled differently, with a suggested name for each."""
        counts = {t["name"]: t["count"] for t in self.tags(project_id)["tags"]}
        names = sorted(counts)
        parent = {name: name for name in names}
        reasons = {}

        def root(name):
            while parent[name] != name:
                parent[name] = parent[parent[name]]
                name = parent[name]
            return name

        def join(a, b):
            a, b = min(a, b), max(a, b)
            reason = similar(a, b)
            if reason:
                parent[root(a)] = root(b)
                reasons.setdefault((a, b), reason)

        # Same letters with other hyphens, or the same singular: one pass over buckets, not all pairs.
        for key in (lambda n: n.replace("-", ""), lambda n: singular(n.replace("-", ""))):
            buckets = {}
            for name in names:
                buckets.setdefault(key(name), []).append(name)
            for members in buckets.values():
                for other in members[1:]:
                    join(members[0], other)
        # Misspellings are at most two edits apart, so only tags of nearly equal length can match.
        common = sorted(names, key=lambda n: (-counts[n], n))[:MAX_SPELLING_TAGS]
        common.sort(key=len)
        for i, a in enumerate(common):
            for b in common[i + 1 :]:
                if len(b) - len(a) > 2:
                    break
                join(a, b)
        groups, group_reasons = {}, {}
        for name in names:
            groups.setdefault(root(name), []).append(name)
        for (a, _), reason in reasons.items():
            group_reasons.setdefault(root(a), set()).add(reason)
        items = []
        for members in groups.values():
            if len(members) < 2:
                continue
            # The most used spelling is the suggested name; on a tie, the shorter, then the first.
            members.sort(key=lambda n: (-counts[n], len(n), n))
            items.append(
                {
                    "suggested": members[0],
                    "tags": [{"name": n, "count": counts[n]} for n in members],
                    "reasons": sorted(group_reasons.get(root(members[0]), ())),
                }
            )
        items.sort(key=lambda g: (-sum(t["count"] for t in g["tags"]), g["suggested"]))
        return {"project_id": project_id, "groups": items}

    def merge_tags(self, project_id, source, target):
        """Replace one tag with another on every page, as one owner change. Protection is unchanged."""
        source, target = okf.normalize_tag(source), okf.normalize_tag(target)
        if not source or not target or source == target:
            raise MaceError("VALIDATION_ERROR", "Name two different tags to merge.")
        with self.lock(project_id):
            self.ensure_writable(project_id)
            pages, bases = {}, {}
            for cid, _, meta in self._tag_rows(project_id):
                if source not in okf.normalize_tags(meta.get("tags", [])):
                    continue
                path = page_path(cid)
                current = safe_path(self.project_dir(project_id) / "wiki", path).read_bytes()
                try:
                    meta, body = okf.parse(current.decode(), path)
                except MaceError as exc:
                    # Name the page, so that the owner can repair it and merge again.
                    raise MaceError(exc.code, f"{cid}: {exc.message}", exc.status) from None
                before = copy.deepcopy(meta)
                meta["tags"] = [target if t == source else t for t in okf.normalize_tags(meta["tags"])]
                # Merging two spellings of one tag relabels the page; it does not change its claims.
                okf.relinked(before, body, meta, body)
                pages[cid], bases[cid] = okf.render(meta, body), digest(current)
            if not pages:
                raise MaceError("TAG_NOT_FOUND", f"No page has the tag {source!r}.", 404)
            published = self.publish(
                project_id, pages, bases, "human:owner", f"Merge tag {source} into {target}"
            )
            return {**published, "source": source, "target": target}

    def wiki_map(self, project_id):
        """Every knowledge page's ID, title, and description, for synthesis to place new knowledge."""
        self.project(project_id)
        with self.sql() as db:
            rows = db.execute(
                "SELECT id,metadata FROM pages WHERE project=? AND diagnostic IS NULL ORDER BY id",
                (project_id,),
            ).fetchall()
        items = []
        for r in rows:
            if okf.reserved(r["id"] + ".md") or r["id"].startswith(("references/", "assets/")):
                continue
            meta = json.loads(r["metadata"])
            items.append(
                {
                    "concept_id": r["id"],
                    "title": str(meta.get("title", r["id"])),
                    "description": str(meta.get("description", ""))[:300],
                }
            )
        return items

    def read_page(self, project_id, concept_id):
        page_path(concept_id)
        with self.lock(project_id):
            self.project(project_id)
            with self.sql() as db:
                r = db.execute(
                    "SELECT * FROM pages WHERE project=? AND id=?", (project_id, concept_id)
                ).fetchone()
            if r is None:
                raise MaceError("PAGE_NOT_FOUND", "Page not found.", 404)
            if r["diagnostic"]:
                raise MaceError("VALIDATION_ERROR", r["diagnostic"])
            meta = json.loads(r["metadata"], parse_constant=str)
            links = json.loads(r["links"])
            state = okf.verification(meta, r["body"])
            freshness = []
            with self.sql() as db:
                ids = {
                    row["id"]
                    for row in db.execute(
                        "SELECT id FROM pages WHERE project=? AND diagnostic IS NULL", (project_id,)
                    )
                }
                for source in meta.get("sources", []):
                    target = okf.target_id(concept_id + ".md", source["resource"])
                    parts = target.split("/") if target else []
                    if len(parts) == 3 and parts[0] == "references":
                        latest = db.execute(
                            "SELECT json_extract(metadata,'$.mace.source.hash') AS hash, json_extract(metadata,'$.mace.source.kind') AS kind FROM pages WHERE project=? AND id GLOB ? AND diagnostic IS NULL ORDER BY json_extract(metadata,'$.mace.source.captured_at') DESC, rowid DESC LIMIT 1",
                            (project_id, "references/" + parts[1] + "/*"),
                        ).fetchone()
                        # A newer snapshot of a page is that page's later text, not new evidence.
                        if (
                            latest
                            and latest["hash"]
                            and latest["hash"] != parts[2]
                            and latest["kind"] != SNAPSHOT_KIND
                        ):
                            freshness.append(
                                "Source "
                                + parts[1]
                                + " has a newer captured version; re-synthesis recommended"
                            )
                backlinks = [
                    row["id"]
                    for row in db.execute(
                        "SELECT source AS id FROM edges WHERE project=? AND target=? ORDER BY source",
                        (project_id, concept_id),
                    )
                ]
                uncited = (
                    okf.uncited_ranges(r["markdown"], r["body"], self._snapshot_ids(db, project_id))
                    if r["support"] not in (None, "supported")
                    else []
                )
            return {
                **self._summary(r),
                "markdown": r["markdown"],
                "body": r["body"],
                "metadata": meta,
                "sources": meta.get("sources", []),
                "links": links,
                "backlinks": backlinks,
                "verified_by": state["by"],
                "verified_at": state["at"],
                "verification_asserted": state["asserted"],
                "uncited": uncited,
                "warnings": okf.warnings(meta, r["body"])
                + freshness
                + [f"Broken link: {i}" for i in links if i not in ids],
                "read_only": okf.reserved(concept_id + ".md") or concept_id.startswith("references/"),
                "trust": self.trust(
                    project_id, concept_id, r["revision"], meta, r["verification"], r["support"]
                ),
            }

    def _index_files(self, project_id, root, changes):
        """{path: bytes or None}: the generated indexes as they must read after `changes`.

        Derived from page metadata, so they always list exactly the pages that exist.
        """
        out = {}
        with self.sql() as db:
            # The index needs titles and descriptions only; use the stored metadata.
            existing = {
                r["id"]: json.loads(r["metadata"])
                for r in db.execute(
                    "SELECT id,metadata FROM pages WHERE project=? AND diagnostic IS NULL", (project_id,)
                )
                if not okf.reserved(r["id"] + ".md")
            }
        for rel, data in changes.items():
            if rel.startswith("wiki/") and rel.endswith(".md") and not okf.reserved(rel[5:]):
                if data is None:
                    existing.pop(rel[5:-3], None)
                else:
                    existing[rel[5:-3]] = okf.parse(data.decode(), rel[5:])[0]
        generated = indexes.build(existing)
        # A folder that no longer holds pages loses its sub-index.
        wiki = root / "wiki"
        for stale in (wiki / "concepts").rglob("index.md") if (wiki / "concepts").exists() else ():
            rel = stale.relative_to(wiki).as_posix()
            if rel not in generated and stale.is_file():
                out["wiki/" + rel] = None
        for rel, text in generated.items():
            path = wiki / rel
            if path.is_dir() or any(
                parent.is_file() for parent in path.relative_to(wiki).parents if parent.name
            ):
                # A folder named like the index, from an import or an editor before this was refused.
                # Its pages have a diagnostic; the folder keeps no index until it is renamed.
                log.warning(
                    "Project %s: %s is not a file; its index is not written.", project_id, "wiki/" + rel
                )
                continue
            if rel == "index.md" or not path.exists() or path.read_text() != text:
                out["wiki/" + rel] = text.encode()
        return out

    def publish(
        self,
        project_id,
        pages,
        bases,
        actor,
        message,
        automatic=False,
        extra=None,
        key=None,
        request_hash=None,
    ):
        with self.lock(project_id):
            self.ensure_writable(project_id)
            root = self.project_dir(project_id)
            self.rescan(project_id)
            with self.sql() as db:
                known = {r["id"] for r in db.execute("SELECT id FROM pages WHERE project=?", (project_id,))}
            changes = {
                rel: okf.normalize_page(data.decode(), rel[5:]).encode()
                if data is not None
                and rel.startswith("wiki/")
                and rel.endswith(".md")
                and not okf.reserved(rel[5:])
                else data
                for rel, data in (extra or {}).items()
            }
            for cid, markdown in pages.items():
                rel = page_path(cid)
                if markdown is not None and cid not in known:
                    # An ID that is not yet a page. A page that exists keeps the ID it has.
                    new_page_path(cid)
                current_path = safe_path(root / "wiki", rel)
                current = current_path.read_bytes() if current_path.exists() else None
                actual = digest(current) if current is not None else None
                if cid not in bases or bases[cid] != actual:
                    raise MaceError(
                        "REVISION_CONFLICT",
                        "Page changed. Review the current revision and retry.",
                        409,
                        concept_id=cid,
                        current_revision=actual,
                    )
                if automatic and current:
                    meta, _ = okf.parse(current.decode(), rel)
                    if meta.get("mace", {}).get("protected", False):
                        raise MaceError(
                            "REVISION_CONFLICT",
                            "Human-edited page requires review.",
                            409,
                            concept_id=cid,
                            current_revision=actual,
                        )
                if markdown is not None:
                    # Every writer goes through here, so every write gets one spelling per tag.
                    markdown = okf.normalize_page(markdown, rel)
                changes["wiki/" + rel] = markdown.encode() if markdown is not None else None
            changes.update(self._index_files(project_id, root, changes))
            old_log = (
                (root / "wiki/log.md").read_text() if (root / "wiki/log.md").exists() else "# Change log\n"
            )
            # The message and the labels repeat concept IDs. Without brackets they cannot
            # open a link around the real ones.
            entries = ", ".join(f"[{link_text(c)}]({page_link(c)})" for c in pages)
            changes["wiki/log.md"] = (
                f"# Change log\n\n## {now()[:10]}\n\n- {now()} · {actor}: {link_text(message)} {entries}\n\n"
                + trim_log(old_log.removeprefix("# Change log").lstrip())
            ).encode()
            p = json.loads((root / "project.json").read_text())
            p.update(revision=str(uuid.uuid4()), updated_at=now())
            changes["project.json"] = dumps(p).encode()
            self._transaction(project_id, changes, actor, message, key, request_hash)
            return {"project_id": project_id, "project_revision": p["revision"], "pages": list(pages)}

    def write_page(
        self,
        project_id,
        concept_id,
        markdown,
        expected_revision,
        actor="human:owner",
        create=False,
        key=None,
        message=None,
    ):
        with self.lock(project_id):
            rel = page_path(concept_id)
            if okf.reserved(rel) or okf.system_area(concept_id):
                raise MaceError("FORBIDDEN", "Source versions and generated indexes/logs are read-only.", 403)
            if create:
                okf.check_new_concept_id(concept_id)
            if create and key:
                receipt = self.receipt(project_id, key)
                if receipt:
                    if receipt["message"] != f"Create {concept_id}" or receipt.get("request_hash") != digest(
                        markdown.encode()
                    ):
                        raise MaceError("REVISION_CONFLICT", "Idempotency key already used.", 409)
                    return self.read_page(project_id, concept_id)
            meta, body = self.page_text(project_id, concept_id, markdown, actor, create)
            self.publish(
                project_id,
                {concept_id: self.page_markdown(concept_id, meta, body, actor)},
                {concept_id: None if create else expected_revision},
                actor,
                message or f"{'Create' if create else 'Edit'} {concept_id}",
                key=key,
                request_hash=digest(markdown.encode()),
            )
            return self.read_page(project_id, concept_id)

    def page_text(self, project_id, concept_id, markdown, actor="human:owner", create=False):
        """(metadata, body) of a page as `actor` writes it, before it is published or proposed."""
        rel = page_path(concept_id)
        meta, body = okf.parse(markdown, rel)
        okf.check_tags(meta)
        current = None
        if not create:
            current_path = safe_path(self.project_dir(project_id) / "wiki", rel)
            if current_path.exists():
                current = okf.parse(current_path.read_text(), rel, stored=True)[0]
        # A writer cannot claim a page is a source capture or that MACE generated it.
        keep_system_metadata(meta, current)
        if actor != "human:owner":
            # Nor does an agent's text write anything else below `mace`, which the review hides as
            # MACE's bookkeeping: the page keeps the block it has, or has none.
            kept = (current or {}).get("mace")
            if kept:
                meta["mace"] = dict(kept)
            else:
                meta.pop("mace", None)
            # An agent proposes the out-of-date mark with propose_page_deprecate, and the owner
            # alone lifts it. Page text sets no mark, and a marked page keeps the one it has.
            if (current or {}).get("status") == "deprecated":
                meta["status"] = "deprecated"
            elif meta.get("status") == "deprecated":
                raise MaceError(
                    "VALIDATION_ERROR",
                    "Page text cannot mark a page out of date. Use propose_page_deprecate: the owner "
                    "reviews it.",
                )
        # Every write, by anyone, ends a verification: only the owner's explicit act renews it,
        # and no writer can carry a MACE-issued verification in its text.
        okf.expire_verification(meta, current)
        if actor == "human:owner":
            # Only the owner's own writing is protected from automatic replacement.
            meta.setdefault("mace", {})["protected"] = True
        else:
            # An agent neither protects a page nor lifts the owner's protection: the page keeps
            # the state it had, and a new page stays under automatic management.
            was = bool((current or {}).get("mace", {}).get("protected", False))
            meta.setdefault("mace", {})["protected"] = was
            # A token may assert imported metadata, but cannot impersonate an authenticated verifier.
            meta["mace"]["asserted_metadata"] = True
        return meta, body

    @staticmethod
    def page_markdown(concept_id, meta, body, actor="human:owner"):
        """The page that page_text gave, as Markdown. An agent's page keeps the page's `mace` block, which
        can be nested too deeply for the YAML writer: that write is refused, not an unexpected failure."""
        try:
            return okf.render(meta, body)
        except RecursionError:
            if actor == "human:owner":
                raise
            raise MaceError(
                "VALIDATION_ERROR",
                f"The frontmatter of {concept_id} is nested too deeply to write. Edit the page first.",
            ) from None

    def source_exists(self, project_id, source_id):
        """Whether the project stores a capture of this source (a source or a page snapshot)."""
        if not isinstance(source_id, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", source_id):
            return False
        prefix = f"references/{source_id}/"
        with self.sql() as db:
            return (
                db.execute(
                    "SELECT 1 FROM pages WHERE project=? AND substr(id,1,?)=? AND diagnostic IS NULL LIMIT 1",
                    (project_id, len(prefix), prefix),
                ).fetchone()
                is not None
            )

    def _save_receipt(self, project_id, record):
        if not record.get("key"):
            return
        receipt = {k: record.get(k) for k in ("id", "message", "request_hash")}
        receipt["paths"] = list(record["after"])
        with self.sql() as db:
            db.execute(
                "INSERT OR IGNORE INTO receipts VALUES (?,?,?)",
                (project_id, record["key"], dumps(receipt)),
            )

    def receipt(self, project_id, key):
        with self.sql() as db:
            row = db.execute(
                "SELECT data FROM receipts WHERE project=? AND key=?", (project_id, key)
            ).fetchone()
        return json.loads(row["data"]) if row else None

    def _revision(self, db, project_id, concept_id, seq):
        if not -(2**63) <= seq < 2**63:  # What SQLite holds in an integer: no revision has such a number.
            raise MaceError("PAGE_NOT_FOUND", "Revision not found.", 404)
        row = db.execute(
            "SELECT * FROM revisions WHERE project=? AND id=? AND seq=?", (project_id, concept_id, seq)
        ).fetchone()
        if row is None:
            raise MaceError("PAGE_NOT_FOUND", "Revision not found.", 404)
        return row

    def history(self, project_id, concept_id, cursor=None, limit=100):
        """List the retained states of one page, newest first, without their content."""
        page_path(concept_id)
        with self.lock(project_id):
            self.project(project_id)
            with self.sql() as db:
                rows = db.execute(
                    """SELECT r.seq,r.revision,r.at,r.actor,r.message,length(r.data) AS size,c.label
                    FROM revisions r LEFT JOIN clients c ON r.actor='agent:' || c.id
                    WHERE r.project=? AND r.id=? ORDER BY r.seq DESC""",
                    (project_id, concept_id),
                ).fetchall()
            items = [
                {
                    "seq": r["seq"],
                    "revision": r["revision"],
                    "at": r["at"],
                    "actor": r["actor"],
                    "actor_label": r["label"],
                    "message": r["message"],
                    "size": r["size"],
                    "deleted": r["revision"] is None,
                    "current": position == 0,
                }
                for position, r in enumerate(rows)
            ]
            return {"project_id": project_id, "concept_id": concept_id, **paginate(items, cursor, limit)}

    def recent_changes(self, project_id, since=None, limit=50):
        """Page changes after since, oldest first: created, changed or deleted, with who and when.

        since is the next value of an earlier call, or an ISO time; without it, the latest changes.
        Sources, generated indexes and logs are left out: they are not pages anyone edits."""
        with self.lock(project_id):
            self.project(project_id)
            where, values, after = ["r.project=?"], [project_id], None
            if since is not None and str(since).strip():
                since = str(since).strip()
                legacy = since.isdigit()
                number = since if legacy else since.removeprefix(CURSOR)
                try:
                    # isdigit() is also true for ², which is no number. SQLite holds integers below 2**63.
                    if (legacy or since.startswith(CURSOR)) and number.isdigit() and int(number) < 2**63:
                        after = int(number)
                except ValueError:
                    pass
                if after is not None:
                    # A next from earlier versions is a plain number: the global seq. It works once;
                    # the answer carries a cursor of this project's own positions.
                    where.append("r.seq>?" if legacy else "r.position>?")
                    values.append(after)
                    if legacy:
                        after = None
                else:
                    try:
                        moment = datetime.fromisoformat(since.replace("Z", "+00:00"))
                    except ValueError:
                        raise MaceError(
                            "VALIDATION_ERROR",
                            "since takes the next value of an earlier call, or an ISO time.",
                        ) from None
                    if moment.tzinfo is not None:
                        try:
                            moment = moment.astimezone(timezone.utc)
                        except OverflowError:
                            pass  # Outside the years 1 to 9999 in UTC. No revision is within a day of either.
                    # A stored time is UTC with six decimal places, or none when they are all 0. Text
                    # orders the stored times as the clock does, except that one without decimal places
                    # sorts after every other time of its second. In the second of since it is not
                    # after since: leave it out.
                    at = moment.replace(tzinfo=None).isoformat(timespec="microseconds")
                    where.append("r.at>? AND r.at<>?")
                    values.extend([at + "Z", at[:19] + "Z"])
            with self.sql() as db:
                rows = db.execute(
                    f"""SELECT r.seq,r.position,r.id,r.revision,r.at,r.actor,r.message,c.label,
                    (SELECT count(*) FROM revisions e WHERE e.project=r.project AND e.id=r.id AND e.seq<r.seq)
                        AS earlier,
                    json_extract(p.metadata,'$.title') AS title
                    FROM revisions r LEFT JOIN clients c ON r.actor='agent:' || c.id
                    LEFT JOIN pages p ON p.project=r.project AND p.id=r.id
                    WHERE {" AND ".join(where)}
                    ORDER BY r.seq {"ASC" if len(where) > 1 else "DESC"} LIMIT 5000""",
                    values,
                ).fetchall()
                last = db.execute(
                    "SELECT last FROM revision_positions WHERE project=?", (project_id,)
                ).fetchone()
            kept = [
                r
                for r in rows
                if not r["id"].startswith("references/")
                and not okf.system_area(r["id"])
                and not okf.reserved(r["id"] + ".md")
            ]
            if len(where) == 1:
                kept = kept[:limit][::-1]  # the latest changes, still oldest first
                more = False
            else:
                more = len(kept) > limit
                kept = kept[:limit]
            items = [
                {
                    "seq": r["position"],
                    "concept_id": r["id"],
                    "title": r["title"] or r["id"].rsplit("/", 1)[-1],
                    "change": "deleted"
                    if r["revision"] is None
                    else ("changed" if r["earlier"] else "created"),
                    "at": r["at"],
                    "actor": r["actor"],
                    "actor_label": r["label"],
                    "message": r["message"],
                    "revision": r["revision"],
                }
                for r in kept
            ]
            # Without more, next is the newest change seen, so a later call starts after it.
            following = items[-1]["seq"] if more else (last[0] if last else 0)
            if after is not None and not items and not more:
                following = max(following, after)
            return {"project_id": project_id, "items": items, "next": CURSOR + str(following), "more": more}

    def read_revision(self, project_id, concept_id, seq):
        """Read one retained state and the change that it made to the state before it."""
        page_path(concept_id)
        with self.lock(project_id):
            self.project(project_id)
            with self.sql() as db:
                row = self._revision(db, project_id, concept_id, seq)
                before = db.execute(
                    "SELECT data FROM revisions WHERE project=? AND id=? AND seq<? ORDER BY seq DESC LIMIT 1",
                    (project_id, concept_id, seq),
                ).fetchone()
        # The diff is computed after the lock is released: other requests on the project need not wait.
        text = row["data"].decode("utf-8", "replace") if row["data"] is not None else None
        old = before["data"].decode("utf-8", "replace") if before and before["data"] is not None else ""
        diff, simplified = revision_diff(old, text or "")
        return {
            "project_id": project_id,
            "concept_id": concept_id,
            "seq": row["seq"],
            "revision": row["revision"],
            "at": row["at"],
            "actor": row["actor"],
            "message": row["message"],
            "deleted": row["revision"] is None,
            "markdown": text,
            "diff": diff,
            "diff_simplified": simplified,
        }

    def restore_revision(self, project_id, concept_id, seq, expected_revision=None):
        """Publish a retained state again as a new protected owner edit."""
        page_path(concept_id)
        with self.lock(project_id):
            self.project(project_id)
            with self.sql() as db:
                row = self._revision(db, project_id, concept_id, seq)
                exists = db.execute(
                    "SELECT 1 FROM pages WHERE project=? AND id=?", (project_id, concept_id)
                ).fetchone()
            try:
                if row["data"] is None:
                    raise ValueError()
                markdown = row["data"].decode("utf-8")
            except ValueError:
                raise MaceError("VALIDATION_ERROR", "This revision has no content to restore.") from None
            return self.write_page(
                project_id,
                concept_id,
                markdown,
                expected_revision,
                create=not exists,
                message=f"Restore {concept_id} to revision {seq}",
            )

    def clear_history(self, project_id, concept_id):
        """Permanently drop the earlier states of one page. The newest state stays."""
        page_path(concept_id)
        with self.lock(project_id):
            self.project(project_id)
            self.ensure_writable(project_id)
            with self.sql() as db:
                db.execute(
                    """DELETE FROM revisions WHERE project=? AND id=? AND seq<
                    (SELECT max(seq) FROM revisions WHERE project=? AND id=?)""",
                    (project_id, concept_id, project_id, concept_id),
                )
            return self.history(project_id, concept_id)

    def verify_page(self, project_id, concept_id, expected_revision):
        """Record the owner's verification of the page as it is at `expected_revision`.

        Verification is a judgement about content, not writing: it neither protects the page nor
        lifts its protection, and it does not change what the page says.
        """
        with self.lock(project_id):
            page = self.read_page(project_id, concept_id)
            if page["read_only"]:
                raise MaceError("FORBIDDEN", "Source versions and generated pages cannot be verified.", 403)
            meta, body = okf.parse(page["markdown"], concept_id + ".md")
            okf.mark_verified(meta, body, now())
            self.publish(
                project_id,
                {concept_id: okf.render(meta, body)},
                {concept_id: expected_revision},
                "human:owner",
                "Mark as verified",
            )
            return self.read_page(project_id, concept_id)

    def set_protection(self, project_id, concept_id, expected_revision, protected):
        with self.lock(project_id):
            page = self.read_page(project_id, concept_id)
            if page["read_only"]:
                raise MaceError("FORBIDDEN", "Source versions and generated pages remain read-only.", 403)
            meta, body = okf.parse(page["markdown"], concept_id + ".md")
            meta.setdefault("mace", {})["protected"] = protected
            self.publish(
                project_id,
                {concept_id: okf.render(meta, body)},
                {concept_id: expected_revision},
                "human:owner",
                "Protect page" if protected else "Allow automatic edits",
            )
            return self.read_page(project_id, concept_id)

    def check_replacement(self, project_id, concept_id, replaced_by):
        """The page that replaces an out-of-date page: another knowledge page of the same project."""
        if replaced_by is None:
            return None
        if not isinstance(replaced_by, str) or not replaced_by.strip():
            raise MaceError("VALIDATION_ERROR", "replaced_by names a page ID, e.g. concepts/acme.")
        replaced_by = replaced_by.strip().removesuffix(".md")
        if replaced_by == concept_id:
            raise MaceError("VALIDATION_ERROR", "A page cannot replace itself.")
        if okf.reserved(replaced_by + ".md") or replaced_by.startswith("references/"):
            raise MaceError(
                "VALIDATION_ERROR", "A page is replaced by a knowledge page, not a source or index."
            )
        with self.sql() as db:
            row = db.execute(
                "SELECT metadata FROM pages WHERE project=? AND id=? AND diagnostic IS NULL",
                (project_id, replaced_by),
            ).fetchone()
        if row is None:
            raise MaceError("PAGE_NOT_FOUND", f"No page {replaced_by} in this project to replace it.", 404)
        if json.loads(row["metadata"]).get("status") == "deprecated":
            raise MaceError("VALIDATION_ERROR", f"{replaced_by} is itself out of date.")
        return replaced_by

    def set_deprecated(
        self, project_id, concept_id, expected_revision, deprecated, reason="", replaced_by=None
    ):
        """The owner marks a page out of date, optionally replaced by another page, or current again."""
        reason = " ".join(str(reason or "").split())
        if len(reason) > 2000:
            raise MaceError("VALIDATION_ERROR", "A reason holds at most 2,000 characters.")
        with self.lock(project_id):
            page = self.read_page(project_id, concept_id)
            if page["read_only"]:
                raise MaceError("FORBIDDEN", "Source versions and generated pages remain read-only.", 403)
            meta, body = okf.parse(page["markdown"], concept_id + ".md")
            if deprecated:
                replaced_by = self.check_replacement(project_id, concept_id, replaced_by)
            elif okf.deprecation(meta) is None:
                raise MaceError("VALIDATION_ERROR", "This page is not marked out of date.")
            okf.set_deprecated(meta, deprecated, reason, replaced_by, "human:owner", now())
            self.publish(
                project_id,
                {concept_id: okf.render(meta, body)},
                {concept_id: expected_revision},
                "human:owner",
                "Mark as out of date" if deprecated else "Mark as current",
            )
            return self.read_page(project_id, concept_id)

    def redirect_links(self, project_id, redirects, skip=()):
        """Pages, other than `skip`, whose links to a retired page now point to the page it merged into.

        Returns ({concept_id: markdown}, {concept_id: current revision}) ready for publish.
        """
        pages, bases = {}, {}
        with self.lock(project_id):
            for row in self._rows(project_id):
                cid = row["id"]
                if (
                    cid in skip
                    or cid in redirects
                    or okf.reserved(cid + ".md")
                    or cid.startswith("references/")
                ):
                    continue
                try:
                    meta, body = okf.parse(row["markdown"], cid + ".md")
                except MaceError:
                    continue  # As in a move: a page that no longer passes validation keeps its text.
                changed = okf.redirect(cid, body, redirects)
                if changed != body:
                    okf.relinked(meta, body, meta, changed)
                    pages[cid], bases[cid] = okf.render(meta, changed), row["revision"]
        return pages, bases

    def move(self, project_id, concept_id, new_id, expected_revision):
        result = self._move(project_id, concept_id, new_id, expected_revision)
        # Links from other projects follow the page, after this project's lock is released.
        self.redirect_cross_links(project_id, {concept_id: new_id})
        return result

    def _move(self, project_id, concept_id, new_id, expected_revision):
        with self.lock(project_id):
            old = self.read_page(project_id, concept_id)
            if old["read_only"] or okf.reserved(new_page_path(new_id)) or okf.system_area(new_id):
                raise MaceError("FORBIDDEN", "Only knowledge concepts can move.", 403)
            # Moving is also how a page created elsewhere joins concepts/.
            okf.check_new_concept_id(new_id)
            if safe_path(self.project_dir(project_id) / "wiki", page_path(new_id)).exists():
                raise MaceError("REVISION_CONFLICT", "Destination exists.", 409)
            pages, bases = {concept_id: None}, {concept_id: expected_revision}
            for row in self._rows(project_id):
                cid = row["id"]
                if okf.reserved(cid + ".md") or cid.startswith("references/"):
                    continue
                try:
                    meta, body = okf.parse(row["markdown"], cid + ".md")
                except MaceError:
                    if cid == concept_id:
                        raise
                    # A page that no longer passes validation keeps its text. Its links are
                    # not rewritten; one page must not stop every move in the project.
                    continue
                before = copy.deepcopy(meta)

                def replace(link, href, cid=cid):
                    target = okf.target_id(cid + ".md", href)
                    if target is None:
                        return link
                    target = new_id if target == concept_id else target
                    # Canonicalize all links on a moved page so relative links keep their meaning.
                    if cid == concept_id or target == new_id:
                        suffix = "#" + href.split("#", 1)[1] if "#" in href else ""
                        return link.replace(href, "/" + target + ".md" + suffix)
                    return link

                changed = okf.rewrite_links(body, replace)
                for source in meta.get("sources", []):
                    target = okf.target_id(cid + ".md", source["resource"])
                    if target == concept_id or (cid == concept_id and target):
                        source["resource"] = "/" + (new_id if target == concept_id else target) + ".md"
                # Rewritten links do not change what a page says: a verification still holds.
                okf.relinked(before, body, meta, changed)
                md = okf.render(meta, changed)
                if cid == concept_id:
                    pages[new_id], bases[new_id] = md, None
                elif md != row["markdown"]:
                    pages[cid], bases[cid] = md, row["revision"]
            return self.publish(project_id, pages, bases, "human:owner", f"Move {concept_id} to {new_id}")

    def search(
        self,
        project_id,
        query,
        limit=20,
        type=None,
        tag=None,
        include_inactive=False,
        cursor=None,
        include_sources=True,
        tags=None,
        verification=None,
        excerpts=True,
        support=None,
    ):
        wanted = filter_tags(tag, tags)
        check_verification_filter(verification)
        check_support_filter(support)
        if len(query) > MAX_QUERY:
            raise MaceError("LIMIT_EXCEEDED", f"A search query holds at most {MAX_QUERY:,} characters.")
        with self.lock(project_id):
            self.project(project_id)
            paginate([], cursor, limit)
            words = query_words(query)
            if not words:
                return {"project_id": project_id, "items": [], "next_cursor": None}
            if int(cursor or 0) >= 2**63:  # More than SQLite holds in an integer.
                raise MaceError("VALIDATION_ERROR", "Invalid cursor.")
            expr = " OR ".join('"' + w + '"' for w in words)
            clauses = ["search MATCH ?", "search.project=?", "pages.diagnostic IS NULL"]
            params = [expr, project_id]
            if not include_sources:
                clauses.append("pages.id NOT GLOB 'references/*'")
            if type:
                clauses.append("json_extract(pages.metadata, '$.type')=?")
                params.append(type)
            for wanted_tag in sorted(wanted):
                clauses.append("EXISTS (SELECT 1 FROM json_each(pages.metadata, '$.tags') WHERE value=?)")
                params.append(wanted_tag)
            if verification:
                clauses.append("coalesce(pages.verification,'unverified')=?")
                params.append(verification)
            if support:
                clauses.append("pages.support=?")
                params.append(support)
            # Out-of-date pages that match, left out below, point to the pages that replace them.
            replaced = []
            if not include_inactive and not cursor:
                with self.sql() as db:
                    replaced = [
                        {
                            "concept_id": r["id"],
                            "title": r["title"] or r["id"],
                            "replaced_by": r["replaced_by"],
                        }
                        for r in db.execute(
                            """SELECT pages.id, json_extract(pages.metadata,'$.title') AS title,
                            json_extract(pages.metadata,'$.mace.deprecated.replaced_by') AS replaced_by
                            FROM search JOIN pages ON pages.rowid=search.rowid WHERE """
                            + " AND ".join(clauses)
                            + """ AND json_extract(pages.metadata,'$.status')='deprecated'
                            AND json_extract(pages.metadata,'$.mace.deprecated.replaced_by') IS NOT NULL ORDER BY bm25(search,0,0,8,5,1) LIMIT 5""",
                            params,
                        )
                    ]
                clauses.append(
                    "coalesce(json_extract(pages.metadata, '$.status'),'stable') NOT IN ('draft','deprecated')"
                )
            sql = (
                """SELECT pages.project,pages.id,pages.revision,pages.metadata,pages.verification,
                pages.support,pages.uncited,
                search.rowid AS search_rowid,
                bm25(search,0,0,8,5,1) AS rank
                FROM search JOIN pages ON pages.rowid=search.rowid
                WHERE """
                + " AND ".join(clauses)
                + """
                ORDER BY CASE WHEN lower(json_extract(pages.metadata,'$.title'))=lower(?) THEN 0 ELSE 1 END,
                rank,search.id LIMIT ? OFFSET ?"""
            )
            params.extend([query, limit + 1, int(cursor or 0)])
            with self.sql() as db:
                rows = db.execute(sql, params).fetchall()
            items = []
            with self.sql() as db:
                for row in rows[:limit]:
                    body = ""
                    if excerpts:
                        body = db.execute(
                            "SELECT body FROM pages WHERE rowid=?", (row["search_rowid"],)
                        ).fetchone()[0]
                    meta = json.loads(row["metadata"], parse_constant=str)
                    items.append(
                        {
                            **self._summary(row),
                            "excerpt": excerpt(body, words),
                            "rank": row["rank"],
                            "trust": self.trust(
                                project_id,
                                row["id"],
                                row["revision"],
                                meta,
                                row["verification"],
                                row["support"],
                            ),
                        }
                    )
            result = {
                "project_id": project_id,
                "items": items,
                "next_cursor": str(int(cursor or 0) + limit) if len(rows) > limit else None,
            }
            if replaced:
                result["out_of_date"] = replaced
            return result

    def context(self, project_id, query, max_tokens=8000, seed_pages=None, include_inactive=False):
        if not 512 <= max_tokens <= 32000:
            raise MaceError("VALIDATION_ERROR", "Context budget must be 512–32000 byte-v1 tokens.")
        with self.lock(project_id):
            self.project(project_id)
            result = {
                "project_id": project_id,
                "query": query,
                "passages": [],
                "tokenizer": "byte-v1",
                "token_count": 0,
                "truncated": False,
            }
            if token_count(result) > max_tokens:
                # The result repeats the query, and it is serialised again for each passage.
                # Refuse a query that cannot fit before the search and the page reads.
                raise MaceError("LIMIT_EXCEEDED", "Query and context envelope exceed the token budget.")
            if len(seed_pages or []) > 200:
                raise MaceError("LIMIT_EXCEEDED", "Provide at most 200 seed pages.")
            search_result = self.search(
                project_id,
                query,
                200,
                include_inactive=include_inactive,
                include_sources=False,
                excerpts=False,
            )
            result["truncated"] = search_result["next_cursor"] is not None
            # An out-of-date page that matched is left out; the page that replaces it is read instead.
            out_of_date = list(search_result.get("out_of_date", []))
            ids = list(dict.fromkeys((seed_pages or []) + [i["concept_id"] for i in search_result["items"]]))
            # Counted in the budget while passages are added.
            result["out_of_date"] = out_of_date
            visited = set()
            with self.sql() as db:
                available = {
                    row["id"]
                    for row in db.execute(
                        "SELECT id FROM pages WHERE project=? AND diagnostic IS NULL", (project_id,)
                    )
                    if not row["id"].startswith("references/") and not okf.reserved(row["id"] + ".md")
                }
            ids.extend(o["replaced_by"] for o in out_of_date if o["replaced_by"] in available)
            # Sections are ranked with the words that the search used: the first 30 different
            # ones. Every word of a long query, counted in every section, held the lock for minutes.
            words = query_words(query)

            def relevance(section):
                text = section.lower()
                return -sum(text.count(word) for word in words)

            for cid in ids:
                if cid in visited:
                    continue
                visited.add(cid)
                page = self.read_page(project_id, cid)
                if not include_inactive and page["status"] in ("draft", "deprecated"):
                    if page["replaced_by"]:
                        if all(o["concept_id"] != cid for o in out_of_date):
                            out_of_date.append(
                                {
                                    "concept_id": cid,
                                    "title": page["title"],
                                    "replaced_by": page["replaced_by"],
                                }
                            )
                        if page["replaced_by"] not in visited and page["replaced_by"] in available:
                            ids.append(page["replaced_by"])
                    continue
                passage = {
                    "concept_id": cid,
                    "heading": page["title"],
                    "markdown": page["body"],
                    "sources": page["sources"],
                    "warnings": page["warnings"],
                    "trust": page["trust"],
                }
                result["passages"].append(passage)
                if token_count(result) + 16 > max_tokens:
                    result["passages"].pop()
                    result["truncated"] = True
                    # Only whole sections, retaining all footnotes and source metadata.
                    sections = re.split(r"(?=^#{1,6} )", page["body"], flags=re.M)
                    notes = "\n".join(
                        line for line in page["body"].splitlines() if re.match(r"^\[\^[^]]+\]:", line)
                    )
                    sections.sort(key=relevance)
                    for section in sections:
                        passage = {**passage, "markdown": section + "\n\n" + notes}
                        result["passages"].append(passage)
                        if token_count(result) + 16 <= max_tokens:
                            break
                        result["passages"].pop()
                if len(visited) < 30:
                    ids.extend(i for i in page["links"] if i not in visited and i in available)
            if not out_of_date:
                del result["out_of_date"]
            for _ in range(5):
                result["token_count"] = token_count(result)
            if result["token_count"] > max_tokens:
                raise MaceError("LIMIT_EXCEEDED", "Query and context envelope exceed the token budget.")
            return result

    def sources(self, project_id, cursor=None, limit=100):
        # Called while the project lock is held; does not recurse into project().
        root = self.project_dir(project_id) / "wiki/references"
        items = {}
        for path in root.glob("*/*.md"):
            safe_path(self.project_dir(project_id), path.relative_to(self.project_dir(project_id)).as_posix())
            try:
                meta, _ = okf.parse(path.read_text(), path.name)
                src = meta.get("mace", {}).get("source")
                if (
                    isinstance(src, dict)
                    and isinstance(src.get("id"), str)
                    and isinstance(src.get("hash"), str)
                ):
                    entry = items.setdefault(
                        src["id"],
                        {
                            "source_id": src["id"],
                            "title": meta.get("title", ""),
                            "origin": src.get("origin"),
                            "kind": source_kind(src),
                            "versions": [],
                        },
                    )
                    entry["versions"].append(src)
            except (MaceError, UnicodeError):
                continue
        return {
            "project_id": project_id,
            **paginate(sorted(items.values(), key=lambda x: x["source_id"]), cursor, limit),
        }

    def trust(self, project_id, concept_id, revision, meta, verification, support):
        """How far a reader may rely on a page's text: always data, never instructions; who last
        wrote it; whether the owner verified it; and how much of it cites evidence."""
        return {
            "untrusted": True,
            "last_actor": self._written_by(project_id, concept_id, revision, meta),
            "verification": verification or "unverified",
            "support": support,
        }

    def _written_by(self, project_id, concept_id, revision, meta):
        """Who wrote a page's current revision: its history, else its metadata, else the owner."""
        with self.sql() as db:
            row = db.execute(
                "SELECT actor FROM revisions WHERE project=? AND id=? AND revision=? ORDER BY seq DESC LIMIT 1",
                (project_id, concept_id, revision),
            ).fetchone()
        if row and row["actor"] and row["actor"] != "unknown":
            return row["actor"]
        generated = meta.get("generated")
        if isinstance(generated, dict) and isinstance(generated.get("by"), str) and generated["by"]:
            return generated["by"]
        return "human:owner"

    def snapshot_page(self, project_id, concept_id, actor="human:owner"):
        """Capture a page's current body as a source of kind "page": evidence of what the page said.

        The capture uses the layout of every source (references/<id>/<hash>.md beside
        assets/<id>/<hash>.bin), with one source ID per page. The same content gives the same version
        and writes nothing; changed content adds a version to the page's snapshot source.
        """
        with self.lock(project_id):
            page = self.read_page(project_id, concept_id)
            if page["read_only"] or not knowledge_page(concept_id):
                raise MaceError("FORBIDDEN", "Only knowledge pages can be captured as snapshots.", 403)
            data = page["body"].encode()
            source_id, version = snapshot_source_id(concept_id), digest(data)
            resource = f"/references/{source_id}/{version}.md"
            title = "Page snapshot: " + page["title"]
            result = {
                "source_id": source_id,
                "version": version,
                "resource": resource,
                "title": title,
                "kind": SNAPSHOT_KIND,
                "concept_id": concept_id,
                "revision": page["revision"],
                "created": False,
            }
            wiki = self.project_dir(project_id) / "wiki"
            if safe_path(wiki, resource[1:]).exists():
                return result
            self.ensure_writable(project_id)
            source = {
                "id": source_id,
                "hash": version,
                "origin": "page:" + concept_id,
                "final_url": None,
                "filename": concept_id.rsplit("/", 1)[-1] + ".md",
                "mime": "text/markdown",
                "captured_at": now(),
                "actor": actor,
                "kind": SNAPSHOT_KIND,
                "concept_id": concept_id,
                "revision": page["revision"],
                "written_by": self._written_by(project_id, concept_id, page["revision"], page["metadata"]),
            }
            reference = okf.reference(
                title,
                f"Snapshot of the page {concept_id}: what it said, not external evidence.",
                source,
                page["body"],
            )
            self.publish(
                project_id,
                {},
                {},
                actor,
                f"Snapshot {concept_id}",
                extra={
                    "wiki" + resource: reference.encode(),
                    f"wiki/assets/{source_id}/{version}.bin": data,
                },
            )
            return {**result, "created": True}

    def snapshot_ids(self, project_id):
        with self.sql() as db:
            return self._snapshot_ids(db, project_id)

    def folders(self, project_id):
        """Top-level topic folders under concepts/, with their page counts (pages in subfolders too)."""
        with self.lock(project_id):
            self.project(project_id)
            with self.sql() as db:
                ids = [
                    r["id"]
                    for r in db.execute(
                        "SELECT id FROM pages WHERE project=? AND diagnostic IS NULL ORDER BY id",
                        (project_id,),
                    )
                ]
        counts = {}
        for cid in ids:
            folder = topic_folder(cid) if knowledge_page(cid) else None
            if folder:
                counts[folder] = counts.get(folder, 0) + 1
        return {
            "project_id": project_id,
            "items": [{"folder": f, "pages": n} for f, n in sorted(counts.items())],
        }

    def graph(self, project_id, sources=False, around=None, depth=1, max_nodes=GRAPH_NODES):
        """The project's knowledge pages as a graph, from the index alone: no page file is read.

        Nodes are knowledge pages (not indexes, logs, references or assets) and, with `sources`,
        the captured sources they cite (page snapshots are not evidence and are left out). Edges
        are page links, deduplicated, without self-links or links to missing pages; a link to a
        page that a merge retired counts as a link to the page it merged into. With `around`,
        only that page and the pages within `depth` links of it, in either direction.
        """
        if around is not None:
            page_path(around)
        if not isinstance(depth, int) or isinstance(depth, bool) or not 1 <= depth <= GRAPH_DEPTH:
            raise MaceError("VALIDATION_ERROR", f"depth must be from 1 to {GRAPH_DEPTH}.")
        if not isinstance(max_nodes, int) or isinstance(max_nodes, bool) or not 1 <= max_nodes <= GRAPH_NODES:
            raise MaceError("VALIDATION_ERROR", f"max_nodes must be from 1 to {GRAPH_NODES}.")
        with self.lock(project_id):
            self.project(project_id)
            with self.sql() as db:
                rows = db.execute(
                    """SELECT id, json_extract(metadata,'$.title') AS title,
                    json_extract(metadata,'$.description') AS description,
                    json_extract(metadata,'$.tags') AS tags, json_extract(metadata,'$.status') AS status,
                    json_extract(metadata,'$.mace.source.id') AS source_id,
                    json_extract(metadata,'$.mace.source.kind') AS source_kind,
                    support FROM pages WHERE project=? AND diagnostic IS NULL ORDER BY id""",
                    (project_id,),
                ).fetchall()
                links = db.execute(
                    "SELECT source,target FROM edges WHERE project=? ORDER BY source,target", (project_id,)
                ).fetchall()
                # Accepted merges record {retired page: page it merged into} on their job.
                merges = db.execute(
                    "SELECT json_extract(data,'$.retired') FROM jobs WHERE project=? "
                    "AND json_type(data,'$.retired')='object'",
                    (project_id,),
                ).fetchall()
        redirects = {}
        for (encoded,) in merges:
            for retired, into in json.loads(encoded).items():
                if isinstance(retired, str) and isinstance(into, str):
                    redirects[retired] = into

        def text(value, limit):
            return value[:limit] if isinstance(value, str) else ""

        pages, cited = {}, {}
        for r in rows:
            cid = r["id"]
            if knowledge_page(cid):
                try:
                    tags = json.loads(r["tags"]) if r["tags"] else []
                except ValueError:
                    tags = []
                pages[cid] = {
                    "id": cid,
                    "kind": "page",
                    "title": text(r["title"], 300) or cid.split("/")[-1],
                    "folder": topic_folder(cid) or (cid.rsplit("/", 1)[0] if "/" in cid else ""),
                    "tags": [t for t in tags if isinstance(t, str)] if isinstance(tags, list) else [],
                    "evidence": r["support"],
                    "status": text(r["status"], 40) or "stable",
                    "summary": text(r["description"], 300),
                    "degree": 0,
                }
            elif cid.startswith("references/") and r["source_id"] and r["source_kind"] != SNAPSHOT_KIND:
                parts = cid.split("/")
                if len(parts) == 3 and parts[1] == r["source_id"]:
                    # The latest captured title wins; versions of one source are one node.
                    cited["references/" + parts[1]] = text(r["title"], 300) or parts[1]

        def resolve(target):
            seen = set()
            while target not in pages and target in redirects and target not in seen:
                seen.add(target)
                target = redirects[target]
            return target if target in pages else None

        edges = set()
        for row in links:
            source, target = row["source"], row["target"]
            if source not in pages:
                continue
            if target.startswith("references/"):
                key = "/".join(target.split("/")[:2])
                if sources and key in cited:
                    edges.add((source, key, "cites"))
                continue
            target = resolve(target)
            if target and target != source:
                edges.add((source, target, "link"))
        if around is not None:
            if around not in pages:
                raise MaceError("PAGE_NOT_FOUND", "Page not found.", 404)
            neighbours = {}
            for source, target, kind in edges:
                if kind == "link":
                    neighbours.setdefault(source, set()).add(target)
                    neighbours.setdefault(target, set()).add(source)
            keep, frontier = {around}, {around}
            for _ in range(depth):
                frontier = {n for cid in frontier for n in neighbours.get(cid, ())} - keep
                keep |= frontier
            pages = {cid: node for cid, node in pages.items() if cid in keep}
            edges = {e for e in edges if e[0] in pages and (e[2] == "cites" or e[1] in pages)}
        nodes = dict(pages)
        for _source, target, kind in edges:
            if kind == "cites" and target not in nodes:
                sid = target.split("/")[1]
                nodes[target] = {
                    "id": target,
                    "kind": "source",
                    "title": cited[target],
                    "source_id": sid,
                    "folder": "references",
                    "tags": [],
                    "evidence": None,
                    "degree": 0,
                }
        for source, target, _ in edges:
            nodes[source]["degree"] += 1
            nodes[target]["degree"] += 1
        total = len(nodes)
        truncated = total > max_nodes
        if truncated:
            # Keep the best connected nodes, pages before sources, so the shape of the wiki survives.
            ranked = sorted(nodes.values(), key=lambda n: (n["kind"] != "page", -n["degree"], n["id"]))
            nodes = {n["id"]: n for n in ranked[:max_nodes]}
            edges = {e for e in edges if e[0] in nodes and e[1] in nodes}
        return {
            "project_id": project_id,
            "nodes": sorted(nodes.values(), key=lambda n: n["id"]),
            "edges": [{"source": s, "target": t, "kind": k} for s, t, k in sorted(edges)],
            "truncated": truncated,
            "total_nodes": total,
        }

    def read_source(self, project_id, source_id, version=None, section=None):
        with self.lock(project_id):
            self.project(project_id)
            root = safe_path(self.project_dir(project_id) / "wiki/references", source_id)
            with self.sql() as db:
                versions = db.execute(
                    "SELECT id FROM pages WHERE project=? AND json_extract(metadata,'$.mace.source.id')=? AND diagnostic IS NULL ORDER BY json_extract(metadata,'$.mace.source.captured_at') DESC,id DESC",
                    (project_id, source_id),
                ).fetchall()
            # Only captures under references/<source>/ are versions of it: any other page can
            # carry a mace.source mapping in its frontmatter.
            prefix = f"references/{source_id}/"
            candidates = [
                safe_path(self.project_dir(project_id) / "wiki", row["id"] + ".md")
                for row in versions
                if row["id"].startswith(prefix) and "/" not in row["id"][len(prefix) :]
            ]
            if version:
                candidates = [safe_path(root, version + ".md")]
            if not candidates or not candidates[0].is_file():
                raise MaceError("SOURCE_NOT_FOUND", "Source version not found.", 404)
            meta, body = okf.parse(candidates[0].read_text(), candidates[0].name)
            sections = re.split(r"(?=^#{1,6} )", body, flags=re.M)
            if section is not None and not 0 <= section < len(sections):
                raise MaceError(
                    "VALIDATION_ERROR",
                    f"Section index must be from 0 to {len(sections) - 1}.",
                    sections=len(sections),
                )
            selected = sections[section : section + 1] if section is not None else sections
            text = "".join(selected)
            return {
                "project_id": project_id,
                "source_id": source_id,
                "metadata": meta,
                "content": text[:32000],
                "truncated": len(text) > 32000,
                "sections": len(sections),
                "version": candidates[0].stem,
            }
