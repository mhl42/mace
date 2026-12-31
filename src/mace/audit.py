"""Append-only record of what agent connections did, and of what the owner decided about them.

One row per MCP tool call (reads included, kept compact), vault requests, decisions and collections,
connection changes, and agent proposals and their outcome. Of the calls that the rate limit refuses,
Service.call records one a minute per connection. Rows hold identifiers and outcomes only:
never page text, source text, queries, or vault field values. Vault rows name fields, never their values.
Rows are never updated; rows older than RETENTION_DAYS are removed at startup and once a day.
"""

import json
import time

from . import patch
from .errors import MaceError
from .util import dumps, now

RETENTION_DAYS = 90
MAX_PAGE = 200
SCHEMA = """
CREATE TABLE IF NOT EXISTS audit (seq INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, at TEXT,
    client_id TEXT, actor TEXT, label TEXT, action TEXT, project TEXT, target TEXT, outcome TEXT,
    detail TEXT);
CREATE INDEX IF NOT EXISTS audit_client ON audit(client_id, seq);
CREATE TRIGGER IF NOT EXISTS audit_append_only BEFORE UPDATE ON audit
    BEGIN SELECT RAISE(ABORT, 'The audit log is append-only.'); END;
"""
# Tool arguments that identify what a call touched. Everything else (text, queries, Markdown,
# documents, field values) stays out of the log.
TARGET_ARGS = ("concept_id", "new_concept_id", "source_id", "job_id", "request_id", "topic", "to")
DETAIL_ARGS = (
    "mode",
    "vault_name",
    "around",
    "max_tokens",
    "version",
    "section",
    "status",
    "inbox",
    "interrupt",
)
# A row keeps an argument whole up to this length. The longest IDs that name anything are a page ID
# of 240 characters (util.page_path) and a source ID, the name of a folder of at most 255 bytes
# (util.NAME_BYTES). Project, job and request IDs, topics, vault names and field names are shorter.
MAX_TEXT = 300
# A tool reads a topic by its key (workspace.topic_key) and a section of read_page by its heading path,
# with whitespace collapsed and case folded (patch.find_section). Padding gives another value for the
# same topic or section, so a row keeps a longer one as the tool reads it. A heading path that is
# still longer keeps its start and its end (clip_path).
NORMALIZED_ARGS = ("topic", "section")


def as_read(key, value):
    """A topic or a section heading path as the tool that takes it reads it."""
    from .workspace import topic_key  # Not at the top: workspace imports store, which imports audit.

    if key == "topic":
        return topic_key(value)
    return " > ".join(patch._key(part) for part in value.split(">") if part.strip())


def clip(value):
    """A tool argument as a row keeps it. Text over MAX_TEXT characters is cut and says how long it
    was, so the log never shows the start of a long value as if it were an ID. A number beyond 64
    bits is no setting of any tool: the row says how large it was."""
    if isinstance(value, str) and len(value) > MAX_TEXT:
        return f"{value[:MAX_TEXT]}\u2026 ({len(value):,} characters)"
    if isinstance(value, int) and value.bit_length() > 63:
        return f"(a number of {value.bit_length():,} bits)"
    return value


def clip_path(path):
    """A heading path as a row keeps it. Over MAX_TEXT characters, the row keeps its first 100 and its
    last 200 characters, which name the top heading and the section read, and says how long it was."""
    if len(path) > MAX_TEXT:
        return f"{path[:100]}\u2026{path[-200:]} ({len(path):,} characters)"
    return path


def record(
    store,
    action,
    client_id=None,
    actor="human:owner",
    label=None,
    project_id=None,
    target=None,
    outcome="ok",
    detail=None,
):
    with store.sql() as db:
        db.execute(
            "INSERT INTO audit(ts,at,client_id,actor,label,action,project,target,outcome,detail) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                int(time.time()),
                now(),
                client_id,
                actor,
                label,
                action,
                project_id,
                target,
                outcome,
                dumps(detail) if detail else None,
            ),
        )


def tool_detail(arguments):
    """(target, detail) of a tool call: identifiers and small settings, never content. A topic or a
    section over MAX_TEXT characters is kept as the tool reads it, and detail["normalized"] names it."""
    normalized = [
        k for k in NORMALIZED_ARGS if isinstance(arguments.get(k), str) and len(arguments[k]) > MAX_TEXT
    ]
    arguments = {**arguments, **{k: as_read(k, arguments[k]) for k in normalized}}
    target = next((clip(str(arguments[k])) for k in TARGET_ARGS if arguments.get(k)), None)
    detail = {k: clip(arguments[k]) for k in DETAIL_ARGS if arguments.get(k) is not None}
    if "section" in normalized:
        detail["section"] = clip_path(arguments["section"])
    fields = arguments.get("fields")
    if isinstance(fields, dict):
        # An import carries values the agent extracted: keep the names only.
        detail["fields"] = [clip(k) for k in sorted(str(k) for k in fields)[:20]]
    elif isinstance(fields, list):
        detail["fields"] = [clip(str(f)) for f in fields[:20]]
    if isinstance(arguments.get("projects"), (list, str)):
        detail["projects"] = arguments["projects"] if arguments["projects"] == "all" else "some"
    if normalized:
        detail["normalized"] = normalized
    return target, detail


def listing(store, client_id=None, cursor=None, limit=50):
    """Newest rows first; next_cursor continues with older rows."""
    if not 1 <= limit <= MAX_PAGE:
        raise MaceError("VALIDATION_ERROR", f"limit must be 1–{MAX_PAGE}.")
    try:
        before = int(cursor) if cursor else None
    except ValueError:
        raise MaceError("VALIDATION_ERROR", "Invalid cursor.") from None
    if before is not None and not -(2**63) <= before < 2**63:  # What SQLite holds in an integer.
        raise MaceError("VALIDATION_ERROR", "Invalid cursor.")
    clauses, params = ["1=1"], []
    if client_id:
        clauses.append("client_id=?")
        params.append(client_id)
    if before is not None:
        clauses.append("seq<?")
        params.append(before)
    with store.sql() as db:
        rows = db.execute(
            "SELECT * FROM audit WHERE " + " AND ".join(clauses) + " ORDER BY seq DESC LIMIT ?",
            (*params, limit + 1),
        ).fetchall()
    items = [
        {
            "seq": r["seq"],
            "at": r["at"],
            "client_id": r["client_id"],
            "actor": r["actor"],
            "label": r["label"],
            "action": r["action"],
            "project_id": r["project"],
            "target": r["target"],
            "outcome": r["outcome"],
            "detail": json.loads(r["detail"]) if r["detail"] else {},
        }
        for r in rows[:limit]
    ]
    return {"items": items, "next_cursor": str(items[-1]["seq"]) if len(rows) > limit else None}


def prune(store, days=RETENTION_DAYS):
    with store.sql() as db:
        return db.execute("DELETE FROM audit WHERE ts < ?", (int(time.time()) - days * 86400,)).rowcount
