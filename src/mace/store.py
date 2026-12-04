"""Authoritative files, recoverable publication, and rebuildable SQLite retrieval."""

import base64
import difflib
import fcntl
import json
import os
import re
import sqlite3
import threading
import uuid
from contextlib import ExitStack, contextmanager
from pathlib import Path

from . import okf
from .errors import MaceError
from .limits import PAGE_REVISIONS, REVISION_BYTES
from .util import atomic_write, digest, dumps, fsync_dir, now, page_path, paginate, safe_path, token_count

LOG_ENTRIES = 1000
LOG_TRIMMED = "## Older entries\n\n- Earlier entries were removed to keep this log bounded.\n"


def trim_log(entries):
    """Keep the newest sections. Every publication rewrites and journals the complete log."""
    sections = [part for part in re.split(r"(?m)^(?=## )", entries) if part.strip()]
    recent = [part for part in sections if not part.startswith("## Older entries")]
    if len(recent) < LOG_ENTRIES and len(recent) == len(sections):
        return entries
    return "".join(recent[: LOG_ENTRIES - 1]).rstrip("\n") + "\n\n" + LOG_TRIMMED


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
                links TEXT, diagnostic TEXT, PRIMARY KEY(project,id));
            CREATE VIRTUAL TABLE IF NOT EXISTS search USING fts5(project UNINDEXED, id UNINDEXED,
                title, tags, body, tokenize='unicode61');
            CREATE TABLE IF NOT EXISTS edges (project TEXT, source TEXT, target TEXT, PRIMARY KEY(project,source,target));
            CREATE INDEX IF NOT EXISTS edges_target ON edges(project,target);
            CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, project TEXT, state TEXT, data TEXT);
            CREATE TABLE IF NOT EXISTS clients (id TEXT PRIMARY KEY, label TEXT, hash TEXT UNIQUE,
                writable INTEGER, revoked INTEGER DEFAULT 0, created TEXT, projects TEXT);
            CREATE TABLE IF NOT EXISTS revisions (seq INTEGER PRIMARY KEY AUTOINCREMENT, project TEXT,
                id TEXT, revision TEXT, data BLOB, at TEXT, actor TEXT, message TEXT);
            CREATE INDEX IF NOT EXISTS revisions_page ON revisions(project,id,seq);
            CREATE TABLE IF NOT EXISTS browser_sessions (hash TEXT PRIMARY KEY, csrf TEXT, expires INTEGER);
            CREATE TABLE IF NOT EXISTS receipts (project TEXT, key TEXT, data TEXT,
                PRIMARY KEY(project,key));
        """)
        if "projects" not in {row["name"] for row in self.db.execute("PRAGMA table_info(clients)")}:
            # Connections made before project scopes keep access to every project.
            self.db.execute("ALTER TABLE clients ADD COLUMN projects TEXT")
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
                p["page_count"] = db.execute(
                    "SELECT count(*) FROM pages WHERE project=? AND diagnostic IS NULL", (project_id,)
                ).fetchone()[0]
                p["source_count"] = db.execute(
                    "SELECT count(DISTINCT json_extract(metadata, '$.mace.source.id')) FROM pages WHERE project=? AND id GLOB 'references/*' AND diagnostic IS NULL",
                    (project_id,),
                ).fetchone()[0]
            return p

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
        root = self.project_dir(project_id)
        with self.lock(project_id):
            for d in ("wiki", "journal", "staging"):
                (root / d).mkdir(parents=True, mode=0o700, exist_ok=True)
            self._transaction(
                project_id,
                {
                    "project.json": dumps(p).encode(),
                    "wiki/index.md": b'---\nokf_version: "0.2"\n---\n\n# Knowledge index\n\nNo pages yet.\n',
                    "wiki/log.md": b"# Change log\n",
                },
                "human:owner",
                "Create project",
            )
        return self.project(project_id)

    def ensure_writable(self, project_id):
        if self.project(project_id)["archived"]:
            raise MaceError("FORBIDDEN", "Archived projects are read-only. Unarchive first.", 403)

    def update_project(self, project_id, name=None, description=None, archived=None):
        with self.lock(project_id):
            p = self.project(project_id)
            p.pop("page_count", None)
            p.pop("source_count", None)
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
            return self.project(project_id)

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
        txid = str(uuid.uuid4())
        before = {}
        for rel in changes:
            path = safe_path(root, rel)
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
            except OSError:
                raise  # Storage is unavailable. Keep the journal and try again on the next start.
            except Exception:
                # A record that can never replay must not stop the service. Keep it for
                # inspection; the startup rescan indexes the files that are on disk.
                os.replace(journal, journal.with_suffix(".failed"))
                fsync_dir(journal.parent)
                continue
            journal.unlink()
            fsync_dir(journal.parent)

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
        db.executemany(
            "INSERT INTO revisions(project,id,revision,data,at,actor,message) VALUES (?,?,?,?,?,?,?)",
            [(project_id, cid, revision, blob, at or now(), who, why) for revision, blob, who, why in rows],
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

    def _index_changes(self, project_id, changes, actor=None, message=None, at=None):
        with self.sql() as db:
            for rel, data in changes.items():
                if not rel.startswith("wiki/") or not rel.endswith(".md"):
                    continue
                cid = rel[5:-3]
                db.execute("DELETE FROM edges WHERE project=? AND source=?", (project_id, cid))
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
                inserted = db.execute(
                    "INSERT INTO pages VALUES (?,?,?,?,?,?,?,?)",
                    (project_id, cid, digest(data), markdown, encoded_meta, body, encoded_links, diagnostic),
                )
                if diagnostic is None:
                    db.executemany(
                        "INSERT INTO edges VALUES (?,?,?)", [(project_id, cid, target) for target in links]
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
                safe_path(root / "wiki", rel)
                old = previous.pop(rel[:-3], None)
                stat = path.stat()
                signature = (stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, stat.st_ino)
                cache_key = (project_id, rel)
                if old is not None and self._file_stats.get(cache_key) == signature:
                    continue
                data = path.read_bytes()
                self._file_stats[cache_key] = signature
                if old is None or old["revision"] != digest(data):
                    changes["wiki/" + rel] = data
            for cid in previous:
                self._file_stats.pop((project_id, cid + ".md"), None)
                changes["wiki/" + cid + ".md"] = None
            if changes:
                # Observe only: never rewrite an external file, including an invalid one.
                self._index_changes(project_id, changes, "external:filesystem", "External change observed")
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
        m = json.loads(r["metadata"])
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
        }

    def pages(self, project_id, cursor=None, limit=100, path="", type=None, tag=None):
        with self.lock(project_id):
            self.project(project_id)
            with self.sql() as db:
                # Summaries need metadata only. Do not load every page body for a listing.
                rows = db.execute(
                    "SELECT project,id,revision,metadata FROM pages WHERE project=? AND diagnostic IS NULL ORDER BY id",
                    (project_id,),
                ).fetchall()
            items = [self._summary(r) for r in rows]
            items = [
                i
                for i in items
                if i["concept_id"].startswith(path)
                and (not type or i["type"] == type)
                and (not tag or tag in i["tags"])
            ]
            return {"project_id": project_id, **paginate(items, cursor, limit)}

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
            meta = json.loads(r["metadata"])
            links = json.loads(r["links"])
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
                            "SELECT json_extract(metadata,'$.mace.source.hash') AS hash FROM pages WHERE project=? AND id GLOB ? AND diagnostic IS NULL ORDER BY json_extract(metadata,'$.mace.source.captured_at') DESC, rowid DESC LIMIT 1",
                            (project_id, "references/" + parts[1] + "/*"),
                        ).fetchone()
                        if latest and latest["hash"] and latest["hash"] != parts[2]:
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
            return {
                **self._summary(r),
                "markdown": r["markdown"],
                "body": r["body"],
                "metadata": meta,
                "sources": meta.get("sources", []),
                "links": links,
                "backlinks": backlinks,
                "warnings": okf.warnings(meta)
                + freshness
                + [f"Broken link: {i}" for i in links if i not in ids],
                "read_only": okf.reserved(concept_id + ".md") or concept_id.startswith("references/"),
            }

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
            changes = dict(extra or {})
            for cid, markdown in pages.items():
                rel = page_path(cid)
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
                    okf.parse(markdown, rel)
                changes["wiki/" + rel] = markdown.encode() if markdown is not None else None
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
            index = '---\nokf_version: "0.2"\n---\n\n# Knowledge index\n\n'
            for cid, meta in sorted(existing.items()):
                title = str(meta.get("title", cid)).replace("[", "").replace("]", "").replace("\n", " ")
                index += f"- [{title}](/{cid}.md) — {meta.get('description', '')}\n"
            changes["wiki/index.md"] = index.encode()
            old_log = (
                (root / "wiki/log.md").read_text() if (root / "wiki/log.md").exists() else "# Change log\n"
            )
            entries = ", ".join(f"[{c}](/{c}.md)" for c in pages)
            changes["wiki/log.md"] = (
                f"# Change log\n\n## {now()[:10]}\n\n- {now()} · {actor}: {message} {entries}\n\n"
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
            if okf.reserved(rel) or concept_id.startswith(("references/", "assets/")):
                raise MaceError("FORBIDDEN", "Source versions and generated indexes/logs are read-only.", 403)
            if create and key:
                receipt = self.receipt(project_id, key)
                if receipt:
                    if receipt["message"] != f"Create {concept_id}" or receipt.get("request_hash") != digest(
                        markdown.encode()
                    ):
                        raise MaceError("REVISION_CONFLICT", "Idempotency key already used.", 409)
                    return self.read_page(project_id, concept_id)
            meta, body = okf.parse(markdown, rel)
            if "verified" in meta:
                verifiers = meta["verified"] if isinstance(meta["verified"], list) else [meta["verified"]]
                meta["verified"] = [v for v in verifiers if not v.get("by", "").startswith("mace/")]
                meta.setdefault("mace", {})["verification_stale"] = True
            meta.setdefault("mace", {})["protected"] = True
            if actor != "human:owner":
                # A token may assert imported metadata, but cannot impersonate an authenticated verifier.
                meta["mace"]["asserted_metadata"] = True
            self.publish(
                project_id,
                {concept_id: okf.render(meta, body)},
                {concept_id: None if create else expected_revision},
                actor,
                message or f"{'Create' if create else 'Edit'} {concept_id}",
                key=key,
                request_hash=digest(markdown.encode()),
            )
            return self.read_page(project_id, concept_id)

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
            text = row["data"].decode("utf-8", "replace") if row["data"] is not None else None
            old = before["data"].decode("utf-8", "replace") if before and before["data"] is not None else ""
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
                "diff": "\n".join(
                    difflib.unified_diff(
                        old.splitlines(), (text or "").splitlines(), "before", "this revision", lineterm=""
                    )
                ),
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
            with self.sql() as db:
                db.execute(
                    """DELETE FROM revisions WHERE project=?1 AND id=?2 AND seq<
                    (SELECT max(seq) FROM revisions WHERE project=?1 AND id=?2)""",
                    (project_id, concept_id),
                )
            return self.history(project_id, concept_id)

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

    def move(self, project_id, concept_id, new_id, expected_revision):
        with self.lock(project_id):
            old = self.read_page(project_id, concept_id)
            if (
                old["read_only"]
                or okf.reserved(page_path(new_id))
                or new_id.startswith(("references/", "assets/"))
            ):
                raise MaceError("FORBIDDEN", "Only knowledge concepts can move.", 403)
            if safe_path(self.project_dir(project_id) / "wiki", page_path(new_id)).exists():
                raise MaceError("REVISION_CONFLICT", "Destination exists.", 409)
            pages, bases = {concept_id: None}, {concept_id: expected_revision}
            for row in self._rows(project_id):
                cid = row["id"]
                if okf.reserved(cid + ".md") or cid.startswith("references/"):
                    continue
                meta, body = okf.parse(row["markdown"], cid + ".md")

                def replace(match, cid=cid):
                    href = match.group(1)
                    target = okf.target_id(cid + ".md", href)
                    if target is None:
                        return match.group(0)
                    target = new_id if target == concept_id else target
                    # Canonicalize all links on a moved page so relative links keep their meaning.
                    if cid == concept_id or target == new_id:
                        suffix = "#" + href.split("#", 1)[1] if "#" in href else ""
                        return match.group(0).replace(href, "/" + target + ".md" + suffix)
                    return match.group(0)

                changed = okf.LINK.sub(replace, body)
                for source in meta.get("sources", []):
                    target = okf.target_id(cid + ".md", source["resource"])
                    if target == concept_id or (cid == concept_id and target):
                        source["resource"] = "/" + (new_id if target == concept_id else target) + ".md"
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
    ):
        with self.lock(project_id):
            self.project(project_id)
            paginate([], cursor, limit)
            words = re.findall(r"\w+", query, re.UNICODE)[:30]
            if not words:
                return {"project_id": project_id, "items": [], "next_cursor": None}
            expr = " OR ".join('"' + w + '"' for w in words)
            clauses = ["search MATCH ?", "search.project=?", "pages.diagnostic IS NULL"]
            params = [expr, project_id]
            if not include_sources:
                clauses.append("pages.id NOT GLOB 'references/*'")
            if type:
                clauses.append("json_extract(pages.metadata, '$.type')=?")
                params.append(type)
            if tag:
                clauses.append("EXISTS (SELECT 1 FROM json_each(pages.metadata, '$.tags') WHERE value=?)")
                params.append(tag)
            if not include_inactive:
                clauses.append(
                    "coalesce(json_extract(pages.metadata, '$.status'),'stable') NOT IN ('draft','deprecated')"
                )
            sql = (
                """SELECT pages.project,pages.id,pages.revision,pages.metadata,search.rowid AS search_rowid,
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
                    excerpt = db.execute(
                        "SELECT snippet(search,4,'','','…',40) FROM search WHERE rowid=? AND search MATCH ?",
                        (row["search_rowid"], expr),
                    ).fetchone()[0]
                    items.append({**self._summary(row), "excerpt": excerpt, "rank": row["rank"]})
            return {
                "project_id": project_id,
                "items": items,
                "next_cursor": str(int(cursor or 0) + limit) if len(rows) > limit else None,
            }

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
            if len(seed_pages or []) > 200:
                raise MaceError("LIMIT_EXCEEDED", "Provide at most 200 seed pages.")
            search_result = self.search(
                project_id, query, 200, include_inactive=include_inactive, include_sources=False
            )
            result["truncated"] = search_result["next_cursor"] is not None
            ids = list(dict.fromkeys((seed_pages or []) + [i["concept_id"] for i in search_result["items"]]))
            visited = set()
            with self.sql() as db:
                available = {
                    row["id"]
                    for row in db.execute(
                        "SELECT id FROM pages WHERE project=? AND diagnostic IS NULL", (project_id,)
                    )
                    if not row["id"].startswith("references/") and not okf.reserved(row["id"] + ".md")
                }
            for cid in ids:
                if cid in visited:
                    continue
                visited.add(cid)
                page = self.read_page(project_id, cid)
                if not include_inactive and page["status"] in ("draft", "deprecated"):
                    continue
                passage = {
                    "concept_id": cid,
                    "heading": page["title"],
                    "markdown": page["body"],
                    "sources": page["sources"],
                    "warnings": page["warnings"],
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
                    words = query.lower().split()
                    sections.sort(key=lambda s: -sum(s.lower().count(w) for w in words))
                    for section in sections:
                        passage = {**passage, "markdown": section + "\n\n" + notes}
                        result["passages"].append(passage)
                        if token_count(result) + 16 <= max_tokens:
                            break
                        result["passages"].pop()
                if len(visited) < 30:
                    ids.extend(i for i in page["links"] if i not in visited and i in available)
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

    def read_source(self, project_id, source_id, version=None, section=None):
        with self.lock(project_id):
            self.project(project_id)
            root = safe_path(self.project_dir(project_id) / "wiki/references", source_id)
            with self.sql() as db:
                versions = db.execute(
                    "SELECT id FROM pages WHERE project=? AND json_extract(metadata,'$.mace.source.id')=? AND diagnostic IS NULL ORDER BY json_extract(metadata,'$.mace.source.captured_at') DESC,id DESC",
                    (project_id, source_id),
                ).fetchall()
            candidates = [
                safe_path(self.project_dir(project_id) / "wiki", row["id"] + ".md") for row in versions
            ]
            if version:
                candidates = [safe_path(root, version + ".md")]
            if not candidates or not candidates[0].is_file():
                raise MaceError("PAGE_NOT_FOUND", "Source version not found.", 404)
            meta, body = okf.parse(candidates[0].read_text(), candidates[0].name)
            sections = re.split(r"(?=^#{1,6} )", body, flags=re.M)
            if section is not None and section < 0:
                raise MaceError("VALIDATION_ERROR", "Section index must be non-negative.")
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
