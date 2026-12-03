from . import okf
from .auth import authorize
from .errors import MaceError
from .vault import Vault


class Service:
    """Shared application policy for HTTP and MCP; adapters never write files."""

    def __init__(self, store, jobs, origin="http://127.0.0.1:7820"):
        self.store, self.jobs = store, jobs
        self.vault = Vault(store, origin)

    def call(self, name, principal, **args):
        writes = {"ingest_url", "ingest_text", "create_page", "update_page", "cancel_job"}
        authorize(principal, args.get("project_id"), "write" if name in writes else "read")
        if name == "request_vault_access":
            return self.vault.request(principal, **args)
        if name == "collect_vault_response":
            return self.vault.collect(principal, **args)
        if name == "request_vault_import":
            return self.vault.request_import(principal, **args)
        if name == "list_projects":
            return self.store.projects(**args, only=principal.projects)
        methods = {
            "get_project": self.store.project,
            "list_pages": self.store.pages,
            "read_page": self.store.read_page,
            "search": self.store.search,
            "get_context": self.store.context,
            "list_sources": self.store.sources,
            "read_source": self.store.read_source,
            "get_job": self.jobs.get,
            "cancel_job": self.jobs.cancel,
        }
        if name in methods:
            if args.get("project_id"):
                with self.store.lock(args["project_id"]):
                    self.store.project(args["project_id"])
                    return methods[name](**args)
            return methods[name](**args)
        if name in ("ingest_url", "ingest_text"):
            if name == "ingest_text":
                args["data"] = args.pop("text").encode()
                if not args["title"].endswith((".txt", ".md")):
                    args["title"] += ".txt"
            else:
                args["title"] = "Public URL"
            return self.jobs.enqueue(actor=principal.label, **args)
        if name in ("create_page", "update_page"):
            if not principal.owner:
                meta, body = okf.parse(args["markdown"], args["concept_id"] + ".md")
                if not meta.get("sources"):
                    raise MaceError(
                        "VALIDATION_ERROR", "Agent-authored knowledge must include source provenance."
                    )
            key = args.pop("idempotency_key", None)
            return self.store.write_page(
                actor=principal.label,
                create=name == "create_page",
                key=f"client:{principal.id}:{key}" if key else None,
                expected_revision=args.pop("expected_revision", None),
                **args,
            )
        raise MaceError("VALIDATION_ERROR", "Unknown application operation.")
