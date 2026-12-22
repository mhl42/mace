"""Append-only record of what agent connections did, and of what the owner decided about them.

One row per MCP tool call (reads included, kept compact), vault requests, decisions and collections,
connection changes, and agent proposals and their outcome. Rows hold identifiers and outcomes only:
never page text, source text, queries, or vault field values. Vault rows name fields, never their values.
Rows are never updated; rows older than RETENTION_DAYS are removed at startup and once a day.
"""

import json
import time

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
TARGET_ARGS = ("concept_id", "new_concept_id", "source_id", "job_id", "request_id", "topic")
DETAIL_ARGS = ("mode", "vault_name", "around", "max_tokens", "version", "section", "status")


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
    """(target, detail) of a tool call: identifiers and small settings, never content."""
    target = next((str(arguments[k]) for k in TARGET_ARGS if arguments.get(k)), None)
    detail = {k: arguments[k] for k in DETAIL_ARGS if arguments.get(k) is not None}
    fields = arguments.get("fields")
    if isinstance(fields, dict):
        # An import carries values the agent extracted: keep the names only.
        detail["fields"] = sorted(str(k) for k in fields)[:20]
    elif isinstance(fields, list):
        detail["fields"] = [str(f) for f in fields][:20]
    if isinstance(arguments.get("projects"), (list, str)):
        detail["projects"] = arguments["projects"] if arguments["projects"] == "all" else "some"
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
