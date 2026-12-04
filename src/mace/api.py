import asyncio
import hmac
import os
import re
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.datastructures import Headers

from . import desktop, extract
from .archives import MAX_ARCHIVE, export_project, import_project
from .auth import BROWSER_SESSION_SECONDS, MAX_SCOPE_PROJECTS, OWNER, Credentials, principal_context
from .errors import MaceError
from .fetch import MAX_INPUT
from .jobs import Jobs
from .limits import BATCH_ITEMS, PDF_PAGES, SOURCE_TOKENS
from .mcp_server import build_mcp
from .oauth import OAuth
from .provider import OpenAIProvider
from .service import Service
from .store import Store
from .util import atomic_write, safe_path
from .vault import MAX_DISCLOSURE, MAX_VAULT, Decision, Lock, VaultCreate, VaultRename, VaultWrite
from .vault_fields import FieldExtractor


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


class Restore(StrictModel):
    concept_id: str
    seq: int
    expected_revision: str | None = None


class ClientCreate(StrictModel):
    label: str
    writable: bool = False
    projects: list[str] | None = Field(default=None, max_length=MAX_SCOPE_PROJECTS)


class ClientScope(StrictModel):
    projects: list[str] | None = Field(max_length=MAX_SCOPE_PROJECTS)


class OAuthDecision(StrictModel):
    allow: bool
    writable: bool = False
    projects: list[str] | None = Field(default=None, max_length=MAX_SCOPE_PROJECTS)


class SettingsUpdate(StrictModel):
    model: str | None = None
    api_key: str | None = None
    remove_key: bool = False
    input_budget: int | None = None
    output_budget: int | None = None
    open_vault_requests: bool | None = None


class TextInput(StrictModel):
    title: str
    text: str
    idempotency_key: str | None = None


class URLInput(StrictModel):
    urls: list[str] = Field(min_length=1, max_length=BATCH_ITEMS)


class Resolution(StrictModel):
    accept: bool
    expected_revisions: dict[str, str | None] | None = None
    edited_pages: dict[str, str] | None = None


class Boundary:
    def __init__(self, app, credentials, port, oauth):
        self.app, self.credentials, self.oauth = app, credentials, oauth
        self.hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
        if port == 80:
            self.hosts |= {"127.0.0.1", "localhost", "[::1]"}

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        path, method = scope["path"], scope["method"]
        token_context = None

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
            if headers.get("host") not in self.hosts:
                raise MaceError("FORBIDDEN", "Unrecognized local Host.", 403)
            origin = headers.get("origin")
            if origin and origin != "http://" + headers["host"]:
                raise MaceError("FORBIDDEN", "Cross-origin requests are forbidden.", 403)
            if path.startswith("/api") and headers.get("sec-fetch-site") in ("cross-site", "same-site"):
                raise MaceError("FORBIDDEN", "Open the workspace directly on this computer.", 403)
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
            received = 0

            async def bounded_receive():
                nonlocal received
                message = await receive()
                if message["type"] == "http.request":
                    received += len(message.get("body", b""))
                    if path in ("/authorize", "/token", "/register", "/revoke"):
                        limit = 65536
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
                    if received > limit:
                        raise MaceError("LIMIT_EXCEEDED", "Request exceeds the endpoint body limit.", 413)
                return message

            await self.app(scope, bounded_receive, secure_send)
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


def create_app(data_dir, port=7820, start_workers=True, provider=None, announce=False, host="127.0.0.1"):
    store = Store(Path(data_dir))
    # Document converters must not read the service's own records.
    extract.PRIVATE_PATHS.add(str(store.root))
    credentials = Credentials(store)
    origin = f"http://{'[::1]' if host == '::1' else host}:{port}"
    oauth = OAuth(store, credentials, origin)
    provider = provider or OpenAIProvider(credentials)
    jobs = Jobs(store, provider)
    service = Service(store, jobs, origin)
    vault = service.vault
    if announce:
        # Only the installed service reaches the owner's desktop. Tests and embedders do not.
        vault.opener = lambda url: credentials.settings()["open_vault_requests"] and desktop.open_page(url)
    mcp = build_mcp(service, oauth)
    mcp_app = mcp.streamable_http_app(
        stateless_http=True, json_response=True, host=host, max_request_body_size=MAX_DISCLOSURE + 128 * 1024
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
        while True:
            await asyncio.sleep(5)
            await asyncio.to_thread(vault.prune)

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
            # private directory and record its location for `mace pair`.
            socket_path = Path(tempfile.mkdtemp(prefix="mace-")) / "control.sock"
            server = await asyncio.start_unix_server(local_pair, path=socket_path, limit=128)
            atomic_write(pointer, str(socket_path).encode())
        os.chmod(socket_path, 0o600)
        if announce:
            print(
                f"Open http://{'[::1]' if host == '::1' else host}:{port}\n"
                f"New browser pairing code (10 minutes): {credentials.pairing_code}",
                flush=True,
            )
        try:
            async with mcp.session_manager.run():
                tasks.append(asyncio.create_task(vault_janitor()))
                if start_workers:
                    tasks.extend([asyncio.create_task(jobs.worker()), asyncio.create_task(watcher())])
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
        title="MACE", version="0.1.0", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None
    )
    app.state.store, app.state.credentials, app.state.jobs, app.state.service = (
        store,
        credentials,
        jobs,
        service,
    )
    app.state.mcp = mcp
    app.state.oauth = oauth
    app.add_middleware(Boundary, credentials=credentials, port=port, oauth=oauth)
    app.router.routes.extend(oauth.routes())

    @app.exception_handler(MaceError)
    async def error(request, exc):
        return JSONResponse(exc.result(), status_code=exc.status)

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
        return {"ok": True, "version": "0.1.0"}

    def browser_response(token, csrf):
        response = JSONResponse({"csrf": csrf})
        response.set_cookie(
            "mace_session", token, httponly=True, samesite="strict", max_age=BROWSER_SESSION_SECONDS
        )
        return response

    @app.post("/api/pair")
    def pair(data: Pair):
        return browser_response(*credentials.pair(data.code))

    @app.get("/api/session")
    def session(request: Request):
        token = request.cookies.get("mace_session", "")
        csrf = credentials.session(token, remember=True)
        if not csrf:
            raise MaceError("AUTH_REQUIRED", "Pair this browser with the local service.", 401)
        return browser_response(token, csrf)

    @app.post("/api/logout")
    def logout(request: Request):
        credentials.logout(request.cookies.get("mace_session", ""))
        vault.clear_disclosures()
        response = JSONResponse({"ok": True})
        response.delete_cookie("mace_session")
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
        return store.update_project(project_id, **data.model_dump())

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
    ):
        return store.pages(project_id, cursor, limit, path, type, tag)

    @app.get("/api/projects/{project_id}/page")
    def page(project_id: str, concept_id: str):
        return store.read_page(project_id, concept_id)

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

    @app.post("/api/projects/{project_id}/protection")
    def protection(project_id: str, data: Protection):
        return store.set_protection(project_id, **data.model_dump())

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

    @app.post("/api/projects/{project_id}/move")
    def move(project_id: str, data: Move):
        return store.move(project_id, **data.model_dump())

    @app.get("/api/projects/{project_id}/search")
    def search(
        project_id: str,
        query: str,
        type: str | None = None,
        tag: str | None = None,
        limit: int = 20,
        cursor: str | None = None,
    ):
        return store.search(project_id, query, limit, type, tag, cursor=cursor)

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

    @app.get("/api/projects/{project_id}/jobs/{job_id}/review")
    def review(project_id: str, job_id: str):
        return jobs.review(project_id, job_id)

    @app.post("/api/projects/{project_id}/jobs/{job_id}/review")
    def resolve(project_id: str, job_id: str, data: Resolution):
        return jobs.resolve(project_id, job_id, **data.model_dump())

    @app.get("/api/limits")
    def limits():
        return {
            "max_input_mib": MAX_INPUT // 1024**2,
            "batch_items": BATCH_ITEMS,
            "pdf_pages": PDF_PAGES,
            "source_tokens": SOURCE_TOKENS,
            "mcp_endpoint": oauth.resource,
        }

    @app.get("/api/settings")
    def settings():
        return credentials.settings()

    @app.put("/api/settings")
    def save_settings(data: SettingsUpdate):
        return credentials.save_settings(**data.model_dump())

    @app.post("/api/settings/test")
    async def test_connection():
        return await provider.test()

    @app.get("/api/clients")
    def clients():
        return credentials.clients()

    @app.post("/api/clients")
    def create_client(data: ClientCreate):
        return credentials.create_client(**data.model_dump())

    @app.patch("/api/clients/{client_id}")
    def scope_client(client_id: str, data: ClientScope):
        return credentials.set_projects(client_id, data.projects)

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
