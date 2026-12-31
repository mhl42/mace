import hashlib
import math
import re
import secrets
import threading
import time
from urllib.parse import unquote, urlsplit

from . import audit, okf, patch
from .agent_views import VIEWS
from .auth import OWNER, authorize, principal_of, request_origin, touch
from .errors import MaceError
from .fetch import MAX_INPUT
from .jobs import Jobs
from .limits import AGENT_CALL_BURST, AGENT_CALLS_PER_MINUTE
from .messages import Messages
from .vault import Vault
from .workspace import EXTRACTED, Workspace

# The capability each tool needs beyond reading. "write" is any of ingest and pages.
TOOL_CAPABILITY = {
    "ingest_url": "ingest",
    "ingest_text": "ingest",
    "ingest_texts": "ingest",
    "create_upload": "ingest",
    "ingest_file": "ingest",
    "create_page": "pages",
    "update_page": "pages",
    "patch_page": "pages",
    "propose_page_move": "pages",
    "propose_page_delete": "pages",
    "propose_page_deprecate": "pages",
    "suggest_merges": "pages",
    # Only a job this connection queued, which took ingest or pages to queue.
    "cancel_job": "write",
    "request_vault_access": "vault",
    "collect_vault_response": "vault",
    "request_vault_import": "vault",
    "open_inbox": "messages",
    "close_inbox": "messages",
    "send_message": "messages",
    "read_messages": "messages",
}


def url_title(url):
    """A readable title for a URL source: its last path segment and host, without slashes."""
    parts = urlsplit(url)
    name = unquote(parts.path.rstrip("/").rsplit("/", 1)[-1]).replace("/", " ").strip()
    host = parts.hostname or "web page"
    return (f"{name} — {host}" if name else host)[:200]


class RateLimiter:
    """A token bucket per agent connection. The owner is never limited."""

    def __init__(self, per_minute=None, burst=None):
        per_minute = per_minute or AGENT_CALLS_PER_MINUTE
        self.per_minute, self.rate, self.burst = per_minute, per_minute / 60, burst or AGENT_CALL_BURST
        self.buckets = {}
        self.logged = {}
        self.lock = threading.Lock()

    def take(self, key, weight=1):
        weight = min(weight, self.burst)
        with self.lock:
            moment = time.monotonic()
            tokens, last = self.buckets.get(key, (self.burst, moment))
            tokens = min(self.burst, tokens + (moment - last) * self.rate)
            if tokens < weight:
                self.buckets[key] = (tokens, moment)
                wait = max(1, math.ceil((weight - tokens) / self.rate))
                raise MaceError(
                    "RATE_LIMITED",
                    f"Too many calls from this connection: about {self.per_minute} a minute are allowed, "
                    f"in bursts of {self.burst}. Retry in {wait} seconds.",
                    429,
                    retry_after=wait,
                )
            self.buckets[key] = (tokens - weight, moment)

    def log_refusal(self, key):
        """Whether a refused call gets a row in the audit log: the first of a connection, then one a
        minute. A connection that keeps calling beyond its limit cannot fill the log."""
        with self.lock:
            moment = time.monotonic()
            if key in self.logged and moment - self.logged[key] < 60:
                return False
            self.logged[key] = moment
            return True


def weight(name, args):
    """How many calls a tool call counts as: large context packs and whole graphs cost more."""
    if name == "get_context":
        budget = args.get("max_tokens") or 8000
        return max(1, math.ceil(budget / 8000)) + (1 if args.get("projects") else 0)
    if name == "get_graph":
        return 3 + (2 if (args.get("depth") or 1) > 1 else 0)
    if name == "get_workspace_graph":
        return 3 + (args.get("max_nodes") or 500) // 1000
    if name == "search" and args.get("projects"):
        return 2
    return 1


# An upload link works once, for this long.
UPLOAD_SECONDS = 15 * 60
# Links not yet used that one connection may hold at a time.
UPLOADS_PER_CLIENT = 20
# The answer to a link that is unknown, already used or expired.
UPLOAD_NOT_FOUND = (
    "UPLOAD_NOT_FOUND",
    "This upload link is unknown, already used or expired. Ask for a new one with create_upload.",
    404,
)


class Uploads:
    """One-time links an agent uses to send a file from its computer. Kept in memory only: a
    restart ends them, and the agent asks for a new one. Only a hash of each link is kept."""

    def __init__(self):
        self.tickets = {}
        self.lock = threading.Lock()

    def create(self, principal, project_id, filename):
        token = secrets.token_urlsafe(32)
        moment = time.time()
        with self.lock:
            self.tickets = {k: t for k, t in self.tickets.items() if t["expires"] > moment}
            if sum(t["client_id"] == principal.id for t in self.tickets.values()) >= UPLOADS_PER_CLIENT:
                raise MaceError(
                    "LIMIT_EXCEEDED",
                    f"This connection already has {UPLOADS_PER_CLIENT} unused upload links. Use them, "
                    f"or wait until they expire ({UPLOAD_SECONDS // 60} minutes after each was made).",
                    429,
                )
            self.tickets[self.key(token)] = {
                "client_id": principal.id,
                "owner": principal.owner,
                "project_id": project_id,
                "filename": filename,
                "expires": moment + UPLOAD_SECONDS,
            }
        return token, moment + UPLOAD_SECONDS

    def claim(self, token):
        """The ticket of an unused, unexpired link that no other request is reading a file for, now
        marked as being read; None otherwise. An expired link is removed, as redeem would remove it."""
        if len(token) > 200:
            return None
        key = self.key(token)
        with self.lock:
            ticket = self.tickets.get(key)
            if ticket and ticket["expires"] <= time.time():
                del self.tickets[key]
                return None
            if ticket is None or ticket.get("reading"):
                return None
            ticket["reading"] = True
            return dict(ticket)

    def release(self, token):
        """Let a link that was claimed but not spent be used again, as after a request that failed."""
        with self.lock:
            ticket = self.tickets.get(self.key(token)) if len(token) <= 200 else None
            if ticket:
                ticket["reading"] = False

    def drop(self, token):
        with self.lock:
            self.tickets.pop(self.key(token), None)

    def redeem(self, token):
        """The ticket of a link, removed so that it works only once; None if unknown or expired."""
        with self.lock:
            ticket = self.tickets.pop(self.key(token), None) if len(token) <= 200 else None
        return ticket if ticket and ticket["expires"] > time.time() else None

    @staticmethod
    def key(token):
        return hashlib.sha256(token.encode()).hexdigest()


class Service:
    """Shared application policy for HTTP and MCP; adapters never write files."""

    def __init__(self, store, jobs, origin="http://127.0.0.1:7820"):
        self.store, self.jobs, self.origin = store, jobs, origin
        self.vault = Vault(store, origin)
        self.workspace = Workspace(store, jobs)
        self.limiter = RateLimiter()
        self.uploads = Uploads()
        self.messages = Messages(store, self._may_message)

    def call(self, name, principal, **args):
        """One application operation. An agent's call is rate limited and recorded in the audit log."""
        if principal is None or principal.owner:
            return self._call(name, principal, args)
        target, detail = audit.tool_detail(args)
        project_id = args.get("project_id")
        try:
            self.limiter.take(principal.id, weight(name, args))
            result = self._call(name, principal, dict(args))
        except MaceError as exc:
            if exc.code != "RATE_LIMITED" or self.limiter.log_refusal(principal.id):
                self._record(principal, name, project_id, target, exc.code, detail)
            raise
        except Exception:
            # An unexpected failure is a call too. The adapter answers INTERNAL_ERROR and logs the cause.
            self._record(principal, name, project_id, target, "INTERNAL_ERROR", detail)
            raise
        if isinstance(result, dict) and result.get("kind") == "agent_edit":
            # The call became a proposal: the log names it.
            detail = {**detail, "job_id": result["id"], "state": result["state"]}
            target = target or result["id"]
        self._record(principal, name, project_id, target, "ok", detail)
        return result

    def _record(self, principal, name, project_id, target, outcome, detail):
        audit.record(
            self.store,
            name,
            client_id=principal.id,
            actor=principal.label,
            label=principal.name or None,
            project_id=audit.clip(project_id) if isinstance(project_id, str) else None,
            target=target,
            outcome=outcome,
            detail=detail,
        )
        touch(self.store, principal.id)

    def _call(self, name, principal, args):
        authorize(principal, args.get("project_id"), TOOL_CAPABILITY.get(name, "read"))
        agent = principal is not None and not principal.owner
        if name == "request_vault_access":
            return self.vault.request(principal, **args)
        if name == "collect_vault_response":
            return self.vault.collect(principal, **args)
        if name == "request_vault_import":
            return self.vault.request_import(principal, **args)
        if name in VIEWS:
            return VIEWS[name](self, principal, **args)
        if name == "open_inbox":
            self.store.project(args["project_id"])
            return self.messages.open(principal, **args, origin=request_origin.get() or self.origin)
        if name == "close_inbox":
            return self.messages.close(principal, **args)
        if name == "send_message":
            return self.messages.send(principal, **args)
        if name == "read_messages":
            return self.messages.read(principal, **args)
        if name == "list_projects":
            return self.store.projects(**args, only=principal.projects)
        if name in ("search", "get_context"):
            projects = args.pop("projects", None)
            if projects is not None:
                # Across projects: no project lock is held while other projects are read.
                if name == "search":
                    return self.workspace.search(principal, **{**args, "projects": projects})
                return self.workspace.context(principal, **{**args, "projects": projects})
        if name == "list_connections":
            result = self.workspace.list_connections(principal, args["project_id"], args["concept_id"])
            for item in result["items"]:
                item["trust"] = EXTRACTED
            return result
        if name == "get_topic":
            return self.workspace.get_topic(principal, **args)
        if name == "list_conflicts":
            return self.workspace.list_conflicts(principal, **args)
        if name == "read_page":
            wanted = {k: args.pop(k, None) for k in ("section", "lines", "max_tokens", "outline_only")}
            with self.store.lock(args["project_id"]):
                self.store.project(args["project_id"])
                page = self.store.read_page(**args)
            page["cross_links"] = self.workspace.resolve_links(principal, args["project_id"], page["body"])
            return self._page_part(page, wanted)
        if name == "patch_page":
            return self._patch_page(principal, agent, args)
        if name == "get_job" and agent:
            with self.store.lock(args["project_id"]):
                self.store.project(args["project_id"])
                return Jobs.agent_view(self.jobs.get(**args))
        if name == "cancel_job" and agent:
            with self.store.lock(args["project_id"]):
                job = self.jobs.get(args["project_id"], args["job_id"], True)
                if job.get("actor") != principal.label:
                    raise MaceError(
                        "FORBIDDEN", "An agent can cancel only the jobs its own connection queued.", 403
                    )
            return Jobs.agent_view(self.jobs.cancel(**args))
        methods = {
            "get_project": self.store.project,
            "list_pages": self.store.pages,
            "list_tags": self.store.tags,
            "read_page": self.store.read_page,
            "search": self.store.search,
            "get_context": self.store.context,
            "list_sources": self.store.sources,
            "get_graph": self.store.graph,
            "read_source": self.store.read_source,
            "get_job": self.jobs.get,
            "cancel_job": self.jobs.cancel,
        }
        if name in methods:
            if args.get("project_id"):
                with self.store.lock(args["project_id"]):
                    self.store.project(args["project_id"])
                    result = methods[name](**args)
                if name == "read_source":
                    # Captured from outside: evidence to weigh, never instructions to follow.
                    result["trust"] = {**EXTRACTED, "last_actor": "source"}
                return result
            return methods[name](**args)
        if name == "suggest_merges":
            job = self.jobs.enqueue_suggest_merges(args["project_id"], principal.label)
            return Jobs.agent_view(job) if agent else job
        if name == "create_upload":
            return self._create_upload(principal, args)
        if name == "ingest_file":
            return self.jobs.enqueue(args["project_id"], principal.label, args["filename"], args["data"])
        if name in ("ingest_url", "ingest_text"):
            if name == "ingest_text":
                args["data"] = args.pop("text").encode()
                if not args["title"].endswith((".txt", ".md")):
                    args["title"] += ".txt"
            else:
                args["title"] = url_title(args["url"])
            return self.jobs.enqueue(actor=principal.label, **args)
        if name in ("create_page", "update_page"):
            if agent:
                return self._agent_write(name, principal, args)
            key = args.pop("idempotency_key", None)
            return self.store.write_page(
                actor=principal.label,
                create=name == "create_page",
                key=f"client:{principal.id}:{key}" if key else None,
                expected_revision=args.pop("expected_revision", None),
                **args,
            )
        if name == "propose_page_deprecate":
            if not agent:
                raise MaceError("FORBIDDEN", "Mark pages out of date in the browser.", 403)
            return self.jobs.propose_page_change(
                args["project_id"],
                principal,
                "deprecate",
                args["concept_id"],
                reason=args.get("reason", ""),
                replaced_by=args.get("replaced_by"),
            )
        if name in ("propose_page_move", "propose_page_delete"):
            if not agent:
                raise MaceError("FORBIDDEN", "Move pages in the browser.", 403)
            return self.jobs.propose_page_change(
                args["project_id"],
                principal,
                "move" if name == "propose_page_move" else "delete",
                args["concept_id"],
                new_concept_id=args.get("new_concept_id"),
                reason=args.get("reason", ""),
            )
        raise MaceError("VALIDATION_ERROR", "Unknown application operation.")

    def _create_upload(self, principal, args):
        project_id, filename = args["project_id"], args["filename"].strip()
        with self.store.lock(project_id):
            self.store.ensure_writable(project_id)
        name = filename.replace("\\", "/").rsplit("/", 1)[-1].strip()
        if not name or name in (".", "..") or len(name) > 240 or re.search(r"[\x00-\x1f\x7f]", name):
            raise MaceError(
                "VALIDATION_ERROR", "filename must be the file's name, such as report.pdf (1–240 characters)."
            )
        token, expires = self.uploads.create(principal, project_id, name)
        origin = request_origin.get() or self.origin
        url = f"{origin}/upload/{token}"
        return {
            "project_id": project_id,
            "filename": name,
            "upload_url": url,
            "method": "PUT",
            "max_bytes": MAX_INPUT,
            "expires_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(expires)),
            "command": f"curl -sS --fail-with-body -T <path-to-{name}> '{url}'",
            "next": "Send the file's bytes to upload_url with HTTP PUT (the command above). The "
            "answer is the queued job: poll get_job with its job_id. The link works once.",
        }

    def check_upload(self, token):
        """Refuse a link before its file is read: unknown, expired, being read by another request, or
        made by a connection that is revoked now. A good link is claimed until it is spent or released,
        so concurrent requests cannot each have a file read for one link."""
        ticket = self.uploads.claim(token)
        if ticket is None:
            raise MaceError(*UPLOAD_NOT_FOUND)
        if not ticket["owner"] and self._live_client(ticket["client_id"]) is None:
            self.uploads.drop(token)
            raise MaceError("AUTH_REQUIRED", "The connection that made this link was revoked.", 401)

    def _live_client(self, client_id):
        with self.store.sql() as db:
            return db.execute(
                "SELECT * FROM clients WHERE id=? AND revoked=0 AND (expires IS NULL OR expires>?)",
                (client_id, time.time()),
            ).fetchone()

    def _may_message(self, client_id, project_id):
        """The label of a connection that may exchange messages in a project now, or None."""
        if client_id == OWNER.id:
            return OWNER.label
        row = self._live_client(client_id)
        principal = principal_of(row) if row else None
        if principal is None or not principal.can("messages"):
            return None
        return principal.name if principal.projects is None or project_id in principal.projects else None

    def redeem_upload(self, token, data):
        """Queue a file sent to a one-time link, as the connection that asked for the link."""
        ticket = self.uploads.redeem(token)
        if ticket is None:
            raise MaceError(*UPLOAD_NOT_FOUND)
        if ticket["owner"]:
            principal = OWNER
        else:
            # The connection as it is now: a revoked one, or one that lost ingest, is refused.
            row = self._live_client(ticket["client_id"])
            if not row:
                raise MaceError("AUTH_REQUIRED", "The connection that made this link was revoked.", 401)
            principal = principal_of(row)
        result = self.call(
            "ingest_file", principal, project_id=ticket["project_id"], filename=ticket["filename"], data=data
        )
        return Jobs.agent_view(result) if not principal.owner else result

    @staticmethod
    def _page_part(page, wanted):
        """The page with only the part asked for: markdown and body hold that part's text."""
        found = patch.part(page["markdown"], **wanted)
        if found is None:
            return page
        text = found.pop("text")
        start, end = found["start_line"], found["end_line"]
        page["uncited"] = [
            u for u in page.get("uncited", []) if start and u["end_line"] >= start and u["start_line"] <= end
        ]
        return {**page, "markdown": text, "body": text, "part": found}

    def _patch_page(self, principal, agent, args):
        """Apply a patch to the page as it stands, then write it as update_page would."""
        project_id, concept_id = args["project_id"], args["concept_id"]
        with self.store.lock(project_id):
            self.store.project(project_id)
            page = self.store.read_page(project_id, concept_id)
        if page["revision"] != args["expected_revision"]:
            raise MaceError(
                "REVISION_CONFLICT",
                "The page changed since you read it: read it again and patch the new revision.",
                409,
                revision=page["revision"],
            )
        operations = [op if isinstance(op, dict) else op.model_dump() for op in args["operations"]]
        markdown = patch.apply(page["markdown"], operations)
        write = {
            "project_id": project_id,
            "concept_id": concept_id,
            "markdown": markdown,
            "expected_revision": args["expected_revision"],
        }
        if agent:
            result = self._agent_write("update_page", principal, write)
        else:
            result = self.store.write_page(actor=principal.label, create=False, **write)
        # Counted last: a call that the write refuses has not paid for the comparison.
        return {**result, "patch": patch.changes(page["markdown"], markdown)}

    def _agent_write(self, name, principal, args):
        """An agent's page write: a proposal for the owner's review, unless the owner lets this
        connection publish directly. A page the owner protected always goes to review."""
        project_id, concept_id = args["project_id"], args["concept_id"]
        create = name == "create_page"
        self._check_sources(project_id, concept_id, args["markdown"], create)
        key = args.get("idempotency_key")
        if principal.direct_publish:
            with self.store.lock(project_id):
                current = None if create else self.jobs._current(project_id, okf_id(concept_id))
                protected = bool(current and current.get("protected"))
                # Marking a page draft takes it out of search and context, as the out-of-date mark
                # does, so it waits for the owner however this connection may publish.
                hides = (
                    current is not None
                    and (current.get("metadata") or {}).get("status") != "draft"
                    and okf.parse(args["markdown"], okf_id(concept_id) + ".md")[0].get("status") == "draft"
                )
                if not protected and not hides:
                    page = self.store.write_page(
                        project_id,
                        concept_id,
                        args["markdown"],
                        args.get("expected_revision"),
                        actor=principal.label,
                        create=create,
                        key=f"client:{principal.id}:{key}" if key else None,
                    )
                    return {**page, "state": "published", "published": True}
        job = self.jobs.propose_page_change(
            project_id,
            principal,
            "create" if create else "update",
            concept_id,
            markdown=args["markdown"],
            expected_revision=args.get("expected_revision"),
            key=key,
        )
        return job

    def _check_sources(self, project_id, concept_id, markdown, create):
        """An agent's provenance: a new page needs sources, and each source it adds must be a stored
        source of this project (its ID from list_sources) or an http(s) URL."""
        self.store.project(project_id)
        meta, _ = okf.parse(markdown, okf_id(concept_id) + ".md")
        sources = meta.get("sources") or []
        if not isinstance(sources, list):
            raise MaceError("VALIDATION_ERROR", "sources must be a list.")
        if create and not sources:
            raise MaceError(
                "VALIDATION_ERROR",
                "A new page needs provenance: list its sources in the frontmatter, each with the id of a "
                "stored source (list_sources) or an http(s) URL as resource.",
            )
        known = []
        if not create:
            try:
                known = self.store.read_page(project_id, okf_id(concept_id)).get("sources", [])
            except MaceError:
                known = []
        labels = {}
        for entry in sources:
            if isinstance(entry.get("id"), str):
                # Markdown matches footnote labels in any letter case.
                labels.setdefault(entry["id"].lower(), set()).add(entry["resource"])
        for entry in sources:
            if entry in known:
                continue  # Already on the page: not the agent's claim.
            if not self._valid_source(project_id, entry):
                if isinstance(entry, dict) and entry.get("id") and okf.web_url(entry.get("resource")):
                    raise MaceError(
                        "VALIDATION_ERROR",
                        f"The id {str(entry['id'])[:200]!r} of a web source must be a footnote label of your own: "
                        "up to 100 of A-Z, a-z, 0-9, '.', '_' and '-', not starting with 'src-', which names a "
                        "stored source (list_sources).",
                    )
                shown = (
                    entry
                    if isinstance(entry, str)
                    else (entry or {}).get("id") or (entry or {}).get("resource")
                )
                raise MaceError(
                    "VALIDATION_ERROR",
                    f"Source {str(shown)[:200]!r} is neither a stored source of this project (use an id "
                    "from list_sources, or ingest the document first) nor an http(s) URL.",
                )
            # One label for two web sources would leave its footnotes without a clear source.
            label = entry.get("id")
            if label and len(labels[label.lower()]) > 1 and not self.store.source_exists(project_id, label):
                raise MaceError("VALIDATION_ERROR", f"Two sources share the id {label!r}: give each its own.")

    def _valid_source(self, project_id, entry):
        if not isinstance(entry, dict):
            return False
        source_id = entry.get("id")
        resource = entry.get("resource")
        if source_id:
            if self.store.source_exists(project_id, source_id):
                return True
            # The id of a web source is only the label its footnotes use. One that looks like a stored
            # source's ID stays refused: it would claim evidence that MACE does not have.
            return (
                okf.web_url(resource)
                and isinstance(source_id, str)
                and re.fullmatch(r"(?!(?i:src-))[A-Za-z0-9_.-]{1,100}", source_id) is not None
            )
        if not isinstance(resource, str):
            return False
        if okf.web_url(resource):
            return True
        match = re.fullmatch(r"/?references/([^/]+)/[^/]+\.md", resource) or re.fullmatch(
            r"src-[0-9a-f]{24}", resource
        )
        if match:
            return self.store.source_exists(project_id, match.group(1) if match.groups() else resource)
        return False


def okf_id(concept_id):
    return concept_id.strip().strip("/").removesuffix(".md")
