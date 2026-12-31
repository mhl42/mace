import asyncio
import hmac
import os
import re
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, File, Query, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from mcp.server.transport_security import TransportSecuritySettings
from pydantic import BaseModel, ConfigDict, Field
from starlette.datastructures import Headers

from . import __version__, audit, desktop, evidence, extract, waiting
from .archives import MAX_ARCHIVE, export_project, import_project
from .auth import (
    BROWSER_SESSION_SECONDS,
    CAPABILITIES,
    DEFAULT_EXPIRY_DAYS,
    MAX_SCOPE_PROJECTS,
    OWNER,
    UNSET,
    WRITE_CAPABILITIES,
    Credentials,
    principal_context,
    request_origin,
)
from .errors import MaceError
from .fetch import MAX_INPUT
from .jobs import Jobs
from .limits import BATCH_ITEMS, PDF_PAGES
from .mcp_server import build_mcp
from .oauth import OAuth
from .origins import allowed_origins
from .origins import public_origin as parse_public_origin
from .schedule import Schedule
from .service import Service
from .store import Store
from .synthesis import ConfiguredProvider
from .util import atomic_write, safe_path
from .vault import MAX_DISCLOSURE, MAX_VAULT, Decision, Lock, VaultCreate, VaultRename, VaultWrite
from .vault_fields import FieldExtractor

# Largest MCP request body: a 20 MiB vault import as base64 plus JSON-RPC framing. A connection
# that can only read sends at most 1 MiB.
MCP_BODY = MAX_DISCLOSURE + 128 * 1024
MCP_READ_BODY = 1024 * 1024


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProjectCreate(StrictModel):
    name: str
    description: str = ""


class Pair(StrictModel):
    code: str = Field(max_length=100)


class FieldInput(StrictModel):
    filename: str = Field(min_length=1, max_length=255)
    data_base64: str = Field(max_length=MAX_DISCLOSURE)


class ProjectUpdate(StrictModel):
    name: str | None = None
    description: str | None = None
    archived: bool | None = None
    connected: bool | None = None


class ConnectionDecision(StrictModel):
    accept: bool
    see_also: bool = False


class ConflictAction(StrictModel):
    action: Literal["update_a", "update_b", "scoped", "dismiss"]


class ProposalDecision(StrictModel):
    accept: bool


class WorkspaceRun(StrictModel):
    confirm: bool = False


class PageWrite(StrictModel):
    concept_id: str
    markdown: str
    expected_revision: str | None = None
    idempotency_key: str | None = None


class Move(StrictModel):
    concept_id: str
    new_id: str
    expected_revision: str


class Protection(StrictModel):
    concept_id: str
    expected_revision: str
    protected: bool


class Deprecation(StrictModel):
    concept_id: str
    expected_revision: str
    deprecated: bool
    reason: str = Field("", max_length=2000)
    replaced_by: str | None = None


class Verification(StrictModel):
    concept_id: str
    expected_revision: str


class Restore(StrictModel):
    concept_id: str
    seq: int
    expected_revision: str | None = None


Capability = Literal["ingest", "pages", "vault", "messages"]


class ClientCreate(StrictModel):
    label: str
    # Without capabilities, writable grants ingest and pages, as before capabilities existed.
    writable: bool = False
    capabilities: list[Capability] | None = Field(default=None, max_length=len(CAPABILITIES))
    direct_publish: bool = False
    projects: list[str] | None = Field(default=None, max_length=MAX_SCOPE_PROJECTS)
    # Days until the token expires; null never expires.
    expires_days: Literal[30, 90, 365] | None = DEFAULT_EXPIRY_DAYS


class ClientUpdate(StrictModel):
    """Fields left out keep their value; projects null means every project."""

    projects: list[str] | None = Field(default=None, max_length=MAX_SCOPE_PROJECTS)
    capabilities: list[Capability] | None = Field(default=None, max_length=len(CAPABILITIES))
    direct_publish: bool | None = None


class OAuthDecision(StrictModel):
    allow: bool
    writable: bool = False
    capabilities: list[Capability] | None = Field(default=None, max_length=len(CAPABILITIES))
    projects: list[str] | None = Field(default=None, max_length=MAX_SCOPE_PROJECTS)


class SettingsUpdate(StrictModel):
    provider: str | None = None
    model: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    remove_key: bool = False
    input_budget: int | None = None
    output_budget: int | None = None
    automatic_budgets: bool = False
    open_vault_requests: bool | None = None


class ScheduleUpdate(StrictModel):
    """The scheduled upkeep; fields left out keep their value. Projects null means every project."""

    # Strict: "yes" is not a boolean and "3" is not a day.
    model_config = ConfigDict(extra="forbid", strict=True)

    enabled: bool | None = None
    frequency: Literal["daily", "weekly", "monthly"] | None = None
    weekday: int | None = Field(default=None, ge=0, le=6)
    day: int | None = Field(default=None, ge=1, le=28)
    time: str | None = Field(default=None, pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
    projects: list[str] | None = Field(default=None, max_length=MAX_SCOPE_PROJECTS)
    reorganise: bool | None = None
    duplicates: bool | None = None
    connections: bool | None = None


class TextInput(StrictModel):
    title: str
    text: str
    idempotency_key: str | None = None


class URLInput(StrictModel):
    urls: list[str] = Field(min_length=1, max_length=BATCH_ITEMS)


class TagMerge(StrictModel):
    source: str = Field(min_length=1, max_length=200)
    target: str = Field(min_length=1, max_length=200)


class Resolution(StrictModel):
    accept: bool
    expected_revisions: dict[str, str | None] | None = None
    edited_pages: dict[str, str] | None = None
    # Mark each accepted page as verified at the revision it is published as.
    mark_verified: bool = False


class PageDecision(StrictModel):
    concept_id: str
    decision: Literal["accept", "reject"]
    markdown: str | None = None
    mark_verified: bool = False


class PageDecisions(StrictModel):
    decisions: list[PageDecision] = Field(min_length=1, max_length=100)


class ChangeRequest(StrictModel):
    note: str = Field(min_length=1, max_length=4000)


class Resynthesis(StrictModel):
    model: str | None = Field(default=None, max_length=150)


class Refresh(StrictModel):
    concept_id: str
    model: str | None = Field(default=None, max_length=150)


class Rerun(StrictModel):
    scope: Literal["all", "failed"] = "all"
    model: str | None = Field(default=None, max_length=150)
    confirm: bool = False


class Improve(StrictModel):
    scope: Literal["all", "folders"] = "all"
    folders: list[str] | None = Field(default=None, max_length=200)
    model: str | None = Field(default=None, max_length=150)
    confirm: bool = False


class FindEvidence(StrictModel):
    scope: Literal["all", "folders", "page"] = "all"
    folders: list[str] | None = Field(default=None, max_length=200)
    concept_id: str | None = Field(default=None, max_length=1000)
    model: str | None = Field(default=None, max_length=150)
    confirm: bool = False


class Boundary:
    def __init__(self, app, credentials, origins, oauth):
        # Host -> the one Origin a browser may pair with it. Loopback hosts pair with http://,
        # a configured public host with its https:// origin. Any other Host is refused.
        self.app, self.credentials, self.oauth, self.origins = app, credentials, oauth, origins

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        path, method = scope["path"], scope["method"]
        token_context = origin_context = None

        async def secure_send(message):
            if message["type"] == "http.response.start":
                message.setdefault("headers", []).extend(
                    [
                        (b"x-content-type-options", b"nosniff"),
                        (b"referrer-policy", b"no-referrer"),
                        (
                            b"content-security-policy",
                            b"default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob: data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
                        ),
                        (b"cache-control", b"no-store"),
                    ]
                )
            await send(message)

        try:
            expected = self.origins.get(headers.get("host"))
            if expected is None:
                raise MaceError("FORBIDDEN", "Unrecognized local Host.", 403)
            origin = headers.get("origin")
            if origin and origin != expected:
                raise MaceError("FORBIDDEN", "Cross-origin requests are forbidden.", 403)
            if path.startswith("/api") and headers.get("sec-fetch-site") in ("cross-site", "same-site"):
                raise MaceError("FORBIDDEN", "Open the workspace directly, not from another site.", 403)
            if method not in ("GET", "HEAD", "OPTIONS") and path.startswith("/api") and not origin:
                raise MaceError("FORBIDDEN", "Browser mutations require the same-origin Origin header.", 403)
            principal = None
            if path.startswith("/mcp"):
                auth = headers.get("authorization", "")
                if not auth.startswith("Bearer "):
                    raise MaceError(
                        "AUTH_REQUIRED", "Connect with OAuth or a client token from Settings.", 401
                    )
                principal = self.oauth.principal(auth[7:])
            elif path.startswith("/api") and path not in ("/api/pair", "/api/health"):
                request = Request(scope)
                session = request.cookies.get("mace_session", "")
                csrf = self.credentials.session(session)
                if not csrf:
                    raise MaceError("AUTH_REQUIRED", "Pair this browser with the local service.", 401)
                if method not in ("GET", "HEAD", "OPTIONS") and not hmac.compare_digest(
                    headers.get("x-mace-csrf", ""), csrf
                ):
                    raise MaceError("FORBIDDEN", "Missing or invalid CSRF token.", 403)
                principal = OWNER
            scope.setdefault("state", {})["principal"] = principal
            token_context = principal_context.set(principal)
            origin_context = request_origin.set(expected)
            # /api/pair is open to every local process. It takes one short code.
            if path in ("/authorize", "/token", "/register", "/revoke", "/api/pair"):
                limit = 65536
            elif path.startswith("/upload/"):
                # A one-time link from create_upload: the file itself, nothing more.
                limit = MAX_INPUT
            elif path.startswith("/mcp"):
                # A read-only connection sends small requests. Sources, pages and vault imports may
                # be large, up to the MCP transport's own limit.
                if principal.capabilities & (WRITE_CAPABILITIES | {"vault"}):
                    limit = MCP_BODY
                else:
                    limit = MCP_READ_BODY
            elif (
                path == "/api/vault"
                or path.startswith("/api/vaults")
                or path.startswith("/api/vault/requests/")
            ):
                limit = MAX_VAULT + 65536
            elif path.startswith("/api/vault/"):
                limit = MAX_DISCLOSURE + 65536
            else:
                limit = MAX_ARCHIVE + 1024 * 1024
            too_large = (
                "LIMIT_EXCEEDED",
                f"Request exceeds this endpoint's body limit of {limit:,} bytes"
                + (
                    " (MCP: 1 MiB for a read-only connection; with ingest, pages or vault, about "
                    f"{MCP_BODY // 1024**2} MiB, which holds a 20 MiB file as base64)."
                    if path.startswith("/mcp")
                    else "."
                ),
                413,
            )
            declared = headers.get("content-length", "")
            if declared.isascii() and declared.isdigit() and int(declared) > limit:
                # Refuse a declared size at once, before the application reads any of the body.
                raise MaceError(*too_large, limit_bytes=limit)
            received, refused, started = 0, False, False

            async def bounded_receive():
                nonlocal received, refused
                if refused:
                    return {"type": "http.disconnect"}
                message = await receive()
                if message["type"] == "http.request":
                    received += len(message.get("body", b""))
                    if received > limit:
                        # A body without Content-Length. End the request for the application as
                        # a closed connection would, and answer in its place below.
                        refused = True
                        return {"type": "http.disconnect"}
                return message

            async def bounded_send(message):
                nonlocal started
                if refused and not started:
                    return  # What the application says about a request that it saw cut off.
                started = started or message["type"] == "http.response.start"
                await secure_send(message)

            try:
                await self.app(scope, bounded_receive, bounded_send)
            except Exception:
                if not refused:
                    raise
            if refused and not started:
                raise MaceError(*too_large, limit_bytes=limit)
        except MaceError as exc:
            challenge = {}
            if path.startswith("/mcp") and exc.status == 401:
                challenge["WWW-Authenticate"] = (
                    f'Bearer resource_metadata="{self.oauth.origin}/.well-known/oauth-protected-resource/mcp"'
                )
            await JSONResponse(exc.result(), status_code=exc.status, headers=challenge)(
                scope, receive, secure_send
            )
        finally:
            if token_context is not None:
                principal_context.reset(token_context)
            if origin_context is not None:
                request_origin.reset(origin_context)


def _control_dir():
    """A new private directory with a short path for the control socket.

    Prefer the systemd runtime directory and then the owner's runtime directory, which
    `mace pair` can reach; a unit with PrivateTmp=yes has a /tmp that no other process sees.
    """
    candidates = [os.environ.get("RUNTIME_DIRECTORY", "").split(":")[0], os.environ.get("XDG_RUNTIME_DIR")]
    if hasattr(os, "getuid"):
        candidates.append(f"/run/user/{os.getuid()}")
    for candidate in candidates:
        if candidate and os.path.isdir(candidate):
            try:
                return tempfile.mkdtemp(prefix="mace-", dir=candidate)
            except OSError:
                continue
    return tempfile.mkdtemp(prefix="mace-")


def create_app(
    data_dir,
    port=7820,
    start_workers=True,
    provider=None,
    announce=False,
    host="127.0.0.1",
    public_origin=None,
):
    store = Store(Path(data_dir))
    # Document converters must not read the service's own records.
    extract.PRIVATE_PATHS.add(str(store.root))
    credentials = Credentials(store)
    origin = f"http://{'[::1]' if host == '::1' else host}:{port}"
    public_host = None
    if public_origin:
        try:
            public_origin, public_host = parse_public_origin(public_origin)
        except ValueError as exc:
            raise MaceError("VALIDATION_ERROR", str(exc), 400) from None
    origins = allowed_origins(port, public_origin, public_host)
    # One canonical OAuth issuer and resource. With a public origin, OAuth clients use it;
    # grants stay bound to the resource they were issued for.
    oauth = OAuth(store, credentials, public_origin or origin)
    provider = provider or ConfiguredProvider(credentials)
    jobs = Jobs(store, provider)
    schedule = Schedule(store, jobs)
    # Vault requests open on this computer's own desktop, so their links stay on loopback.
    service = Service(store, jobs, origin)
    workspace = service.workspace
    schedule.workspace = workspace
    vault = service.vault
    if announce:
        # Only the installed service reaches the owner's desktop. Tests and embedders do not.
        vault.opener = lambda url: credentials.settings()["open_vault_requests"] and desktop.open_page(url)
    mcp = build_mcp(service, oauth)
    mcp_app = mcp.streamable_http_app(
        stateless_http=True,
        json_response=True,
        host=host,
        # The Boundary refuses a larger body first, with a structured LIMIT_EXCEEDED.
        max_request_body_size=MCP_BODY,
        # The SDK's loopback default would refuse the public host. Allow exactly MACE's set.
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=sorted(origins),
            allowed_origins=sorted(set(origins.values())),
        ),
    )
    field_extractor = FieldExtractor(provider)

    async def watcher():
        while True:
            await asyncio.sleep(5)
            cursor = None
            while True:
                projects = await asyncio.to_thread(store.projects, cursor, 200)
                for project in projects["items"]:
                    try:
                        await asyncio.to_thread(store.rescan, project["id"])
                    except Exception:
                        # Never destroy external files on watcher errors, and never let one
                        # project's failure stop change detection for the others.
                        pass
                cursor = projects["next_cursor"]
                if cursor is None:
                    break

    async def vault_janitor():
        pruned = time.monotonic()
        while True:
            await asyncio.sleep(5)
            await asyncio.to_thread(vault.prune)
            if time.monotonic() - pruned > 86400:
                # The audit log keeps 90 days; startup prunes it too.
                pruned = time.monotonic()
                await asyncio.to_thread(audit.prune, store)

    async def local_pair(reader, writer):
        try:
            command = await asyncio.wait_for(reader.readline(), 2)
            if command == b"pair\n":
                writer.write((credentials.new_pairing_code() + "\n").encode())
                await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    @asynccontextmanager
    async def lifespan(app):
        tasks = []
        # Owner-only control channel for `mace pair`. File permissions are the access check.
        socket_path, pointer = store.root / "control.sock", store.root / "control.path"
        socket_path.unlink(missing_ok=True)
        pointer.unlink(missing_ok=True)
        try:
            server = await asyncio.start_unix_server(local_pair, path=socket_path, limit=128)
        except OSError:
            # Socket paths hold about 100 bytes. For a long data directory, use a short
            # private directory and record its location for `mace pair`. It must be one the
            # owner's other processes can see: the systemd unit has a private /tmp.
            socket_path = Path(_control_dir()) / "control.sock"
            server = await asyncio.start_unix_server(local_pair, path=socket_path, limit=128)
            atomic_write(pointer, str(socket_path).encode())
        os.chmod(socket_path, 0o600)
        if announce:
            print(
                f"Open {origin}\n"
                + (f"Public origin (trusted proxy): {public_origin}\n" if public_origin else "")
                + f"New browser pairing code (10 minutes): {credentials.pairing_code}",
                flush=True,
            )
        try:
            async with mcp.session_manager.run():
                tasks.append(asyncio.create_task(vault_janitor()))
                if start_workers:
                    tasks.extend(
                        [
                            asyncio.create_task(jobs.worker()),
                            asyncio.create_task(watcher()),
                            asyncio.create_task(schedule.loop()),
                            asyncio.create_task(workspace.worker()),
                        ]
                    )
                yield
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            server.close()
            await server.wait_closed()
            socket_path.unlink(missing_ok=True)
            if pointer.exists():
                pointer.unlink()
                socket_path.parent.rmdir()
            vault.requests.clear()
            store.close()

    app = FastAPI(
        title="MACE", version=__version__, lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
    )
    app.state.store, app.state.credentials, app.state.jobs, app.state.service = (
        store,
        credentials,
        jobs,
        service,
    )
    app.state.mcp = mcp
    app.state.schedule = schedule
    app.state.workspace = workspace
    app.state.oauth = oauth
    app.add_middleware(Boundary, credentials=credentials, origins=origins, oauth=oauth)
    app.router.routes.extend(oauth.routes())

    @app.exception_handler(MaceError)
    async def error(request, exc):
        return JSONResponse(exc.result(), status_code=exc.status)

    @app.exception_handler(UnicodeEncodeError)
    async def unicode_error(request, exc):
        # JSON admits an escape for a lone surrogate. Such a string cannot be stored as UTF-8.
        return JSONResponse(
            {"error": {"code": "VALIDATION_ERROR", "message": "Text must be valid Unicode."}},
            status_code=400,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        # Pydantic's default response includes the submitted input, which could be an API key.
        return JSONResponse(
            {
                "error": {
                    "code": "VALIDATION_ERROR",
                    "message": "Invalid request fields.",
                    "fields": [{"location": list(e["loc"]), "message": e["msg"]} for e in exc.errors()],
                }
            },
            status_code=422,
        )

    @app.get("/api/health")
    def health():
        return {"ok": True, "version": __version__}

    def secure(request):
        # Only the public origin is HTTPS; loopback http:// browsers would drop a Secure cookie.
        return public_host is not None and request.headers.get("host") == public_host

    def browser_response(request, token, csrf):
        response = JSONResponse({"csrf": csrf})
        response.set_cookie(
            "mace_session",
            token,
            httponly=True,
            samesite="strict",
            secure=secure(request),
            max_age=BROWSER_SESSION_SECONDS,
        )
        return response

    @app.post("/api/pair")
    def pair(data: Pair, request: Request):
        return browser_response(request, *credentials.pair(data.code))

    @app.get("/api/session")
    def session(request: Request):
        token = request.cookies.get("mace_session", "")
        csrf = credentials.session(token, remember=True)
        if not csrf:
            raise MaceError("AUTH_REQUIRED", "Pair this browser with the local service.", 401)
        return browser_response(request, token, csrf)

    @app.post("/api/logout")
    def logout(request: Request):
        credentials.logout(request.cookies.get("mace_session", ""))
        vault.clear_disclosures()
        response = JSONResponse({"ok": True})
        response.delete_cookie("mace_session", httponly=True, samesite="strict", secure=secure(request))
        return response

    @app.get("/api/vault")
    def vault_read():
        return vault.read()

    @app.put("/api/vault")
    def vault_write(data: VaultWrite):
        return vault.write(data.envelope, data.expected_revision)

    @app.get("/api/vaults")
    def vaults():
        return vault.list()

    @app.post("/api/vaults")
    def vault_create(data: VaultCreate):
        return vault.create(data.name, data.envelope)

    @app.get("/api/vaults/{vault_id}")
    def named_vault_read(vault_id: str):
        return vault.snapshot(vault_id)

    @app.put("/api/vaults/{vault_id}")
    def named_vault_write(vault_id: str, data: VaultWrite):
        current = vault.snapshot(vault_id)
        return vault.write(data.envelope, data.expected_revision, vault_id, current["name"])

    @app.patch("/api/vaults/{vault_id}")
    def vault_rename(vault_id: str, data: VaultRename):
        return vault.rename(vault_id, **data.model_dump())

    @app.delete("/api/vaults/{vault_id}")
    def vault_remove(vault_id: str, expected_revision: str):
        return vault.remove(vault_id, expected_revision)

    @app.post("/api/vault/extract-fields")
    async def vault_extract_fields(data: FieldInput):
        return await field_extractor.run(data.filename, data.data_base64)

    @app.post("/api/vault/lock")
    def vault_lock(data: Lock | None = None):
        return vault.clear_disclosures(
            request_id=data.request_id if data else None,
            request_only=data.request_only if data else False,
            vault_id=data.vault_id if data else None,
        )

    @app.get("/api/vault/requests")
    def vault_requests():
        return vault.pending()

    @app.get("/api/vault/requests/{request_id}")
    def vault_approval(request_id: str):
        return vault.approval(request_id)

    @app.get("/api/vault/requests/{request_id}/document")
    def vault_import_document(request_id: str):
        return vault.import_document(request_id)

    @app.post("/api/vault/requests/{request_id}")
    def vault_decide(request_id: str, data: Decision):
        return vault.decide(request_id, **data.model_dump())

    @app.get("/api/oauth/requests/{request_id}")
    def oauth_request(request_id: str):
        return oauth.request(request_id)

    @app.post("/api/oauth/requests/{request_id}")
    def oauth_decision(request_id: str, data: OAuthDecision):
        return oauth.decide(request_id, **data.model_dump())

    @app.get("/api/projects")
    def projects(cursor: str | None = None, limit: int = 100):
        return store.projects(cursor, limit)

    @app.post("/api/projects")
    def create_project(data: ProjectCreate):
        return store.create_project(**data.model_dump())

    @app.post("/api/import")
    async def import_zip(file: UploadFile = File(...)):
        payload = await file.read(MAX_ARCHIVE + 1)
        await file.close()
        return await asyncio.to_thread(import_project, store, payload)

    @app.get("/api/projects/{project_id}")
    def project(project_id: str):
        return store.project(project_id)

    @app.patch("/api/projects/{project_id}")
    def update_project(project_id: str, data: ProjectUpdate):
        values = data.model_dump()
        connected = values.pop("connected")
        if connected is not None:
            store.set_connected(project_id, connected)
        if any(v is not None for v in values.values()) or connected is None:
            return store.update_project(project_id, **values)
        return store.project(project_id)

    @app.get("/api/projects/{project_id}/export")
    def export(project_id: str, full: bool = False):
        data, filename = export_project(store, project_id, full)
        return Response(
            data,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.post("/api/projects/{project_id}/rescan")
    def rescan(project_id: str):
        return store.rescan(project_id)

    @app.get("/api/projects/{project_id}/diagnostics")
    def diagnostics(project_id: str):
        store.project(project_id)
        return store.diagnostics(project_id)

    @app.get("/api/projects/{project_id}/pages")
    def pages(
        project_id: str,
        cursor: str | None = None,
        limit: int = 100,
        path: str = "",
        type: str | None = None,
        tag: str | None = None,
        tags: list[str] | None = Query(None),
        verification: str | None = None,
        support: str | None = None,
    ):
        return store.pages(project_id, cursor, limit, path, type, tag, tags, verification, support)

    @app.get("/api/projects/{project_id}/tags")
    def tags(project_id: str):
        return store.tags(project_id)

    @app.get("/api/projects/{project_id}/tags/similar")
    def similar_tags(project_id: str):
        return store.similar_tags(project_id)

    @app.post("/api/projects/{project_id}/tags/merge")
    def merge_tags(project_id: str, data: TagMerge):
        return store.merge_tags(project_id, **data.model_dump())

    @app.get("/api/projects/{project_id}/page")
    def page(project_id: str, concept_id: str):
        return service.call("read_page", OWNER, project_id=project_id, concept_id=concept_id)

    @app.post("/api/projects/{project_id}/pages")
    def create_page(project_id: str, data: PageWrite):
        return service.call(
            "create_page", OWNER, project_id=project_id, **data.model_dump(exclude={"expected_revision"})
        )

    @app.put("/api/projects/{project_id}/pages")
    def update_page(project_id: str, data: PageWrite):
        if not data.expected_revision:
            raise MaceError("VALIDATION_ERROR", "An expected revision is required.")
        return service.call(
            "update_page", OWNER, project_id=project_id, **data.model_dump(exclude={"idempotency_key"})
        )

    @app.get("/api/projects/{project_id}/history")
    def history(project_id: str, concept_id: str, cursor: str | None = None, limit: int = 100):
        return store.history(project_id, concept_id, cursor, limit)

    @app.delete("/api/projects/{project_id}/history")
    def clear_history(project_id: str, concept_id: str):
        return store.clear_history(project_id, concept_id)

    @app.get("/api/projects/{project_id}/history/{seq}")
    def revision(project_id: str, seq: int, concept_id: str):
        return store.read_revision(project_id, concept_id, seq)

    @app.post("/api/projects/{project_id}/restore")
    def restore(project_id: str, data: Restore):
        return store.restore_revision(project_id, **data.model_dump())

    @app.post("/api/projects/{project_id}/deprecation")
    def deprecation(project_id: str, data: Deprecation):
        return store.set_deprecated(project_id, **data.model_dump())

    @app.post("/api/projects/{project_id}/protection")
    def protection(project_id: str, data: Protection):
        return store.set_protection(project_id, **data.model_dump())

    @app.post("/api/projects/{project_id}/verification")
    def verify(project_id: str, data: Verification):
        # Owner only: no MCP tool reaches this, so agents cannot vouch for a page.
        return store.verify_page(project_id, **data.model_dump())

    @app.post("/api/projects/{project_id}/sources/{source_id}/replace")
    async def replace_source(project_id: str, source_id: str, file: UploadFile = File(...)):
        try:
            data = await file.read(MAX_INPUT + 1)
            return await asyncio.to_thread(
                jobs.enqueue,
                project_id,
                OWNER.label,
                file.filename or "replacement.txt",
                data,
                source_id=source_id,
            )
        finally:
            await file.close()

    @app.post("/api/projects/{project_id}/sources/{source_id}/resynthesize")
    def resynthesize_source(project_id: str, source_id: str, data: Resynthesis | None = None):
        return jobs.enqueue_source(project_id, OWNER.label, source_id, model=(data.model if data else None))

    @app.post("/api/projects/{project_id}/pages/refresh")
    def refresh_page(project_id: str, data: Refresh):
        return jobs.refresh_page(project_id, data.concept_id, OWNER.label, data.model)

    @app.post("/api/projects/{project_id}/rerun")
    def rerun(project_id: str, data: Rerun):
        # Without confirm this only estimates; nothing is queued and no model is called.
        if not data.confirm:
            return jobs.estimate_rerun(project_id, data.scope, data.model)
        return jobs.start_rerun(project_id, OWNER.label, data.scope, data.model)

    @app.post("/api/projects/{project_id}/improve")
    def improve(project_id: str, data: Improve):
        # Owner only, never an MCP tool: each folder is a paid model call. Without confirm this only
        # estimates; nothing is queued and no model is called.
        if not data.confirm:
            return jobs.estimate_improve(project_id, data.scope, data.folders, data.model)
        return jobs.start_improve(project_id, OWNER.label, data.scope, data.folders, data.model)

    @app.post("/api/projects/{project_id}/find-evidence")
    def find_evidence(project_id: str, data: FindEvidence):
        # Owner only, like improve: each run makes paid model calls. Without confirm this only
        # estimates; nothing is queued and no model is called.
        args = (data.scope, data.folders, data.concept_id, data.model)
        if not data.confirm:
            return evidence.estimate(jobs, project_id, *args)
        return evidence.start(jobs, project_id, OWNER.label, *args)

    @app.get("/api/projects/{project_id}/evidence")
    def evidence_results(project_id: str):
        return evidence.results(store, project_id)

    @app.get("/api/projects/{project_id}/graph")
    def graph(project_id: str, sources: bool = False, around: str | None = None, depth: int = 1):
        if around is not None or depth != 1:
            return store.graph(project_id, sources=sources, around=around, depth=depth)
        return workspace.project_graph(OWNER, project_id, sources=sources)

    @app.get("/api/projects/{project_id}/connections")
    def page_connections(project_id: str, concept_id: str):
        store.project(project_id)
        return {
            "items": workspace.connections(OWNER, None, project_id, concept_id),
            "conflicts": workspace.conflicts_for(OWNER, [(project_id, concept_id)]),
        }

    @app.get("/api/workspace/graph")
    def workspace_graph():
        return workspace.workspace_graph(OWNER)

    @app.get("/api/workspace/connections")
    def connections(status: str | None = None, project_id: str | None = None):
        return {"items": workspace.connections(OWNER, status, project_id)}

    @app.post("/api/workspace/connections/{connection_id}")
    def decide_connection(connection_id: str, data: ConnectionDecision):
        return workspace.decide(connection_id, data.accept, data.see_also)

    @app.get("/api/workspace/topics")
    def topics():
        return {"items": workspace.topics(OWNER)}

    @app.get("/api/workspace/runs")
    def workspace_runs():
        return {"items": workspace.runs(), "connected": workspace.store.connected_projects()}

    @app.post("/api/workspace/runs")
    def start_workspace_run(data: WorkspaceRun):
        if not data.confirm:
            return workspace.estimate()
        return workspace.start(OWNER.label)

    @app.get("/api/workspace/conflicts")
    def conflicts(status: str | None = None, project_id: str | None = None, topic: str | None = None):
        return {"items": workspace.conflicts(OWNER, status, project_id, topic)}

    @app.post("/api/workspace/conflicts/{conflict_id}")
    async def resolve_conflict(conflict_id: str, data: ConflictAction):
        return await workspace.resolve_conflict(conflict_id, data.action)

    @app.get("/api/workspace/proposals")
    def page_proposals(project_id: str | None = None):
        return {"items": workspace.proposals(project_id)}

    @app.post("/api/workspace/proposals/{proposal_id}")
    def decide_page_proposal(proposal_id: str, data: ProposalDecision):
        return workspace.decide_proposal(proposal_id, data.accept)

    @app.get("/api/projects/{project_id}/folders")
    def folders(project_id: str):
        return store.folders(project_id)

    @app.get("/api/projects/{project_id}/batches")
    def batches(project_id: str):
        return jobs.list_batches(project_id)

    @app.get("/api/projects/{project_id}/batches/{batch_id}")
    def batch(project_id: str, batch_id: str):
        return jobs.get_batch(project_id, batch_id)

    @app.post("/api/projects/{project_id}/batches/{batch_id}/cancel")
    def cancel_batch(project_id: str, batch_id: str):
        return jobs.cancel_batch(project_id, batch_id)

    @app.post("/api/projects/{project_id}/move")
    def move(project_id: str, data: Move):
        return store.move(project_id, **data.model_dump())

    @app.get("/api/projects/{project_id}/search")
    def search(
        project_id: str,
        query: str,
        type: str | None = None,
        tag: str | None = None,
        tags: list[str] | None = Query(None),
        limit: int = 20,
        cursor: str | None = None,
        verification: str | None = None,
        support: str | None = None,
        projects: list[str] | None = Query(None),
    ):
        if projects:
            return service.workspace.search(
                OWNER,
                project_id,
                query,
                "all" if projects == ["all"] else projects,
                limit,
                cursor,
                type=type,
                tag=tag,
                tags=tags,
                verification=verification,
                support=support,
            )
        return store.search(
            project_id,
            query,
            limit,
            type,
            tag,
            cursor=cursor,
            tags=tags,
            verification=verification,
            support=support,
        )

    @app.get("/api/projects/{project_id}/sources")
    def sources(project_id: str, cursor: str | None = None, limit: int = 100):
        with store.lock(project_id):
            store.project(project_id)
            return store.sources(project_id, cursor, limit)

    @app.get("/api/projects/{project_id}/source")
    def source(project_id: str, source_id: str, version: str | None = None, section: int | None = None):
        return store.read_source(project_id, source_id, version, section)

    @app.get("/api/projects/{project_id}/assets/{source_id}/{version}")
    def asset(project_id: str, source_id: str, version: str):
        source = store.read_source(project_id, source_id, version)
        info = source["metadata"]["mace"]["source"]
        path = safe_path(store.project_dir(project_id) / "wiki/assets", source_id + "/" + version + ".bin")
        # Always download, never render uploaded active content under the application origin.
        mime = info.get("mime", "")
        if not isinstance(mime, str) or not re.fullmatch(r"[a-zA-Z0-9.+-]+/[a-zA-Z0-9.+-]+", mime):
            mime = "application/octet-stream"
        return FileResponse(
            path,
            media_type=mime,
            filename=Path(info["filename"]).name,
            headers={"Content-Security-Policy": "default-src 'none'; sandbox"},
        )

    @app.post("/api/projects/{project_id}/suggest_merges")
    def suggest_merges(project_id: str):
        return service.call("suggest_merges", OWNER, project_id=project_id)

    @app.post("/api/projects/{project_id}/reorganise", deprecated=True)
    def reorganise(project_id: str):
        """Deprecated alias of suggest_merges, kept for one release."""
        return service.call("suggest_merges", OWNER, project_id=project_id)

    @app.post("/api/projects/{project_id}/ingest/text")
    def ingest_text(project_id: str, data: TextInput):
        return service.call("ingest_text", OWNER, project_id=project_id, **data.model_dump())

    @app.post("/api/projects/{project_id}/ingest/urls")
    def ingest_urls(project_id: str, data: URLInput):
        results = []
        for url in data.urls:
            try:
                results.append(
                    service.call("ingest_url", OWNER, project_id=project_id, url=url, idempotency_key=None)
                )
            except MaceError as exc:
                results.append(exc.result())
        return {"project_id": project_id, "items": results}

    @app.post("/api/projects/{project_id}/ingest/files")
    async def ingest_files(project_id: str, files: list[UploadFile] = File(...)):
        if len(files) > BATCH_ITEMS:
            raise MaceError("LIMIT_EXCEEDED", f"Upload at most {BATCH_ITEMS} items per batch.")
        results = []
        for file in files:
            try:
                data = await file.read(MAX_INPUT + 1)
                results.append(
                    await asyncio.to_thread(
                        jobs.enqueue, project_id, OWNER.label, file.filename or "upload", data
                    )
                )
            except MaceError as exc:
                results.append(exc.result())
            finally:
                await file.close()
        return {"project_id": project_id, "items": results}

    @app.api_route("/upload/{token}", methods=["PUT", "POST"])
    async def upload(token: str, request: Request):
        # The link is the credential: create_upload gave it to one agent connection, for one
        # project and file name, to use once. No browser session or bearer token is needed.
        # Without a good link, answer before any of the body is read. The link is spent below.
        service.check_upload(token)
        try:
            data = await request.body()
            if not data:
                raise MaceError("VALIDATION_ERROR", "Send the file's bytes as the request body.")
        except BaseException:
            # The file did not arrive: the link can be used again until it expires.
            service.uploads.release(token)
            raise
        return await asyncio.to_thread(service.redeem_upload, token, data)

    @app.get("/inbox/{token}")
    async def wake(
        token: str,
        after: int = Query(0, ge=0, lt=2**63),
        busy: bool = False,
        waiter: int = Query(0, ge=0, lt=2**63),
    ):
        # The address is the credential: open_inbox gave it to one chat. It tells whether a message
        # waits, never what it says; the chat reads that with its own connection.
        waiting = await service.messages.wait(token, after, busy, waiter)
        return Response(status_code=204) if waiting is None else {"waiting": waiting}

    @app.get("/api/projects/{project_id}/jobs")
    def job_list(project_id: str, cursor: str | None = None, limit: int = 100):
        return jobs.list(project_id, cursor, limit)

    @app.get("/api/projects/{project_id}/jobs/{job_id}")
    def job(project_id: str, job_id: str):
        return jobs.get(project_id, job_id)

    @app.post("/api/projects/{project_id}/jobs/{job_id}/cancel")
    def cancel(project_id: str, job_id: str):
        return jobs.cancel(project_id, job_id)

    @app.post("/api/projects/{project_id}/jobs/{job_id}/retry")
    def retry(project_id: str, job_id: str):
        return jobs.retry(project_id, job_id)

    @app.post("/api/projects/{project_id}/jobs/{job_id}/dismiss")
    def dismiss(project_id: str, job_id: str):
        return jobs.dismiss(project_id, job_id)

    @app.get("/api/waiting")
    def waiting_for_owner():
        return waiting.waiting(jobs, vault, oauth, workspace)

    @app.get("/api/jobs/active")
    def active_jobs():
        return waiting.active(jobs, workspace)

    @app.get("/api/projects/{project_id}/jobs/{job_id}/review")
    def review(project_id: str, job_id: str):
        return jobs.review(project_id, job_id)

    @app.post("/api/projects/{project_id}/jobs/{job_id}/review")
    def resolve(project_id: str, job_id: str, data: Resolution):
        return jobs.resolve(project_id, job_id, **data.model_dump())

    @app.post("/api/projects/{project_id}/jobs/{job_id}/review/pages")
    def decide(project_id: str, job_id: str, data: PageDecisions):
        return jobs.decide(project_id, job_id, [d.model_dump() for d in data.decisions])

    @app.post("/api/projects/{project_id}/jobs/{job_id}/request-changes")
    def request_changes(project_id: str, job_id: str, data: ChangeRequest):
        return jobs.request_changes(project_id, job_id, data.note)

    @app.post("/api/projects/{project_id}/jobs/{job_id}/resynthesize")
    def resynthesize_job(project_id: str, job_id: str):
        return jobs.resynthesize_job(project_id, job_id, OWNER.label)

    @app.get("/api/limits")
    def limits():
        return {
            "max_input_mib": MAX_INPUT // 1024**2,
            "batch_items": BATCH_ITEMS,
            "pdf_pages": PDF_PAGES,
            "source_tokens": jobs.source_limit(),
            "mcp_endpoint": oauth.resource,
            "mcp_body_bytes": MCP_BODY,
            "mcp_read_body_bytes": MCP_READ_BODY,
        }

    @app.get("/api/settings")
    def settings():
        return credentials.settings()

    @app.put("/api/settings")
    def save_settings(data: SettingsUpdate):
        return credentials.save_settings(**data.model_dump())

    # Scheduled upkeep: owner only, like every /api route; no MCP tool reads or changes it.
    @app.get("/api/settings/schedule")
    def get_schedule():
        return schedule.get()

    @app.put("/api/settings/schedule")
    def save_schedule(data: ScheduleUpdate):
        values = {k: v for k, v in data.model_dump().items() if k in data.model_fields_set}
        # Only projects may be null (every project); any other null means "keep".
        values = {k: v for k, v in values.items() if v is not None or k == "projects"}
        return schedule.update(**values)

    @app.post("/api/settings/schedule/run")
    def run_schedule():
        record = schedule.run()
        return {**schedule.get(), "run": record}

    @app.post("/api/settings/test")
    async def test_connection():
        return await provider.test()

    @app.get("/api/settings/models")
    async def local_models():
        return {"items": await provider.local_models()}

    @app.get("/api/clients")
    def clients():
        return credentials.clients()

    @app.post("/api/clients")
    def create_client(data: ClientCreate):
        return credentials.create_client(**data.model_dump())

    @app.patch("/api/clients/{client_id}")
    def update_client(client_id: str, data: ClientUpdate):
        if not data.model_fields_set:
            raise MaceError(
                "VALIDATION_ERROR", "Name what to change: projects, capabilities or direct_publish.", 422
            )
        return credentials.update_client(
            client_id,
            projects=data.projects if "projects" in data.model_fields_set else UNSET,
            capabilities=data.capabilities,
            direct_publish=data.direct_publish,
        )

    @app.get("/api/audit")
    def audit_log(client_id: str | None = None, cursor: str | None = None, limit: int = 50):
        """The agent activity log, newest first; one connection's with client_id."""
        return audit.listing(store, client_id, cursor, limit)

    @app.delete("/api/clients/{client_id}")
    def revoke(client_id: str):
        return credentials.revoke(client_id)

    static = Path(__file__).parent / "static"
    if static.exists():
        app.mount("/assets-ui", StaticFiles(directory=static / "assets-ui"), name="ui-assets")

    @app.get("/")
    def ui():
        if not (static / "index.html").exists():
            return Response("UI not built. Run npm ci && npm run build in frontend/.", status_code=503)
        return FileResponse(static / "index.html")

    # MCP owns /mcp; keep its catch-all mount after all application routes.
    app.mount("/", mcp_app)
    return app
