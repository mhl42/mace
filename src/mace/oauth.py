"""Single-owner OAuth: SDK protocol handlers, local browser consent, opaque credentials."""

import hashlib
import json
import re
import secrets
import threading
import time
import unicodedata
from collections import deque
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

from mcp.server.auth.handlers.authorize import AuthorizationHandler
from mcp.server.auth.handlers.token import TokenHandler
from mcp.server.auth.middleware.client_auth import AuthenticationError, ClientAuthenticator
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.server.auth.routes import build_metadata, create_auth_routes, create_protected_resource_routes
from mcp.server.auth.settings import ClientRegistrationOptions, RevocationOptions
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from pydantic import AnyHttpUrl
from starlette.responses import JSONResponse
from starlette.routing import Route, request_response

from . import audit
from .auth import WRITE_CAPABILITIES, capabilities_list, principal_of
from .errors import MaceError
from .util import dumps, now

READ, WRITE, VAULT = "mace:read", "mace:write", "mace:vault"
SCOPES = [READ, WRITE, VAULT]
# What each OAuth scope lets the owner grant on the consent page. Reading is always granted.
SCOPE_CAPABILITIES = {WRITE: ("ingest", "pages"), VAULT: ("vault",)}
ACCESS_SECONDS, REFRESH_SECONDS = 900, 30 * 86400
MAX_CLIENTS, MAX_PENDING = 256, 100
# Unauthenticated registrations and approval requests per minute, each kind counted for the whole
# service. A per-address count means nothing here: every local client shares the loopback address,
# and every client behind a reverse proxy shares the proxy's. The limit only bounds database churn.
RATE_LIMIT, RATE_WINDOW = 120, 60
# A client registered or an approval requested this recently is in the middle of connecting and is
# never evicted to make room. Each client may have this many pending approvals.
IN_FLIGHT_SECONDS, PENDING_PER_CLIENT = 300, 3


def clean_name(name):
    """A client name without control, format or bidirectional characters, on one line."""
    if not name:
        return name
    kept = "".join(
        " " if c.isspace() else c for c in name if c.isspace() or unicodedata.category(c) not in ("Cc", "Cf")
    )
    return " ".join(kept.split()) or None


def hashed(value):
    return hashlib.sha256(value.encode()).hexdigest()


class GrantCode(AuthorizationCode):
    grant_id: str


class GrantRefresh(RefreshToken):
    grant_id: str


class OAuth:
    def __init__(self, store, credentials, origin):
        self.store, self.credentials = store, credentials
        self.origin, self.resource = origin, origin + "/mcp"
        self.issuer = origin + "/"
        self.registration = ClientRegistrationOptions(
            enabled=True, valid_scopes=SCOPES, default_scopes=SCOPES
        )
        self.revocation = RevocationOptions(enabled=True)
        self.rate_lock = threading.Lock()
        self.attempts = {}
        with store.sql() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS oauth_clients (id TEXT PRIMARY KEY, data TEXT, created INTEGER);
                CREATE TABLE IF NOT EXISTS oauth_requests (hash TEXT PRIMARY KEY, data TEXT, expires INTEGER);
                CREATE TABLE IF NOT EXISTS oauth_codes (
                    hash TEXT PRIMARY KEY, grant_id TEXT, data TEXT, expires INTEGER);
                CREATE TABLE IF NOT EXISTS oauth_grants (id TEXT PRIMARY KEY, client TEXT, resource TEXT);
                CREATE TABLE IF NOT EXISTS oauth_tokens (
                    hash TEXT PRIMARY KEY, kind TEXT, grant_id TEXT, scopes TEXT,
                    expires INTEGER, used INTEGER DEFAULT 0);
            """)
            if "scopes" not in {row["name"] for row in db.execute("PRAGMA table_info(oauth_grants)")}:
                # The scopes each grant was approved with. Grants made before mace:vault existed
                # keep NULL: their connections were given vault by migration, and their tokens
                # never name mace:vault. A grant whose live tokens show mace:vault was approved
                # with it, so its scopes are the union of what its tokens carry.
                db.execute("ALTER TABLE oauth_grants ADD COLUMN scopes TEXT")
                carried = {}
                for row in db.execute("SELECT grant_id, scopes FROM oauth_tokens"):
                    carried.setdefault(row["grant_id"], set()).update(json.loads(row["scopes"]))
                for grant_id, scopes in carried.items():
                    if VAULT in scopes:
                        db.execute(
                            "UPDATE oauth_grants SET scopes=? WHERE id=?",
                            (dumps([s for s in SCOPES if s in scopes]), grant_id),
                        )

    def _cleanup(self, db):
        timestamp = int(time.time())
        for table in ("oauth_requests", "oauth_codes", "oauth_tokens"):
            db.execute(f"DELETE FROM {table} WHERE expires < ?", (timestamp,))

    async def get_client(self, client_id):
        with self.store.sql() as db:
            row = db.execute("SELECT data FROM oauth_clients WHERE id=?", (client_id,)).fetchone()
        return OAuthClientInformationFull.model_validate_json(row["data"]) if row else None

    def allow(self, kind):
        """Whether the service accepts another unauthenticated request of this kind now."""
        moment = time.monotonic()
        with self.rate_lock:
            times = self.attempts.setdefault(kind, deque())
            while times and moment - times[0] >= RATE_WINDOW:
                times.popleft()
            if len(times) >= RATE_LIMIT:
                return False
            times.append(moment)
            return True

    def limited(self, kind, app):
        async def endpoint(scope, receive, send):
            if scope["type"] == "http" and scope.get("method") != "OPTIONS":
                if not self.allow(kind):
                    response = JSONResponse(
                        {"error": "slow_down", "error_description": "Too many requests. Wait a minute."},
                        status_code=429,
                        headers={"Retry-After": str(RATE_WINDOW)},
                    )
                    return await response(scope, receive, send)
            await app(scope, receive, send)

        return endpoint

    async def register_client(self, client_info):
        # Shown to the owner on the approval page: no control, zero-width or direction-changing text.
        client_info.client_name = clean_name(client_info.client_name)
        data = client_info.model_dump_json()
        if len(data) > 16384 or len(client_info.client_name or "") > 120:
            raise RegistrationError("invalid_client_metadata", "Client metadata is too large.")
        if not 1 <= len(client_info.redirect_uris or []) <= 10:
            raise RegistrationError("invalid_redirect_uri", "Provide 1–10 callback URLs.")
        for uri in client_info.redirect_uris:
            url = urlsplit(str(uri))
            if (
                len(str(uri)) > 2048
                or url.username
                or url.password
                or url.fragment
                or not url.hostname
                or not (
                    url.scheme == "https"
                    or (url.scheme == "http" and url.hostname in ("127.0.0.1", "localhost", "::1"))
                )
                or {"code", "state", "error", "iss"}.intersection(parse_qs(url.query))
            ):
                raise RegistrationError("invalid_redirect_uri", "Use an HTTPS or loopback HTTP callback URL.")
        if READ not in (client_info.scope or "").split():
            raise RegistrationError("invalid_client_metadata", "mace:read is required.")
        if not set(client_info.grant_types) <= {"authorization_code", "refresh_token"}:
            raise RegistrationError("invalid_client_metadata", "Unsupported grant type.")
        with self.store.sql() as db:
            self._cleanup(db)
            db.execute(
                """DELETE FROM oauth_clients WHERE created < ?
                AND id NOT IN (SELECT client FROM oauth_grants)
                AND id NOT IN (SELECT json_extract(data,'$.client_id') FROM oauth_requests)""",
                (int(time.time()) - 86400,),
            )
            # Registration is unauthenticated: when full, the oldest clients the owner never
            # approved make room, rather than letting anyone block new connections.
            excess = db.execute("SELECT count(*) FROM oauth_clients").fetchone()[0] - MAX_CLIENTS + 1
            stale = []
            if excess > 0:
                stale = [
                    r[0]
                    for r in db.execute(
                        """SELECT id FROM oauth_clients WHERE id NOT IN (SELECT client FROM oauth_grants)
                        AND created < ?
                        ORDER BY id IN (SELECT json_extract(data,'$.client_id') FROM oauth_requests),
                        created, rowid LIMIT ?""",
                        (int(time.time()) - IN_FLIGHT_SECONDS, excess),
                    )
                ]
            full = len(stale) < excess
            if not full:
                for client_id in stale:
                    db.execute(
                        "DELETE FROM oauth_requests WHERE json_extract(data,'$.client_id')=?", (client_id,)
                    )
                    db.execute("DELETE FROM oauth_clients WHERE id=?", (client_id,))
                db.execute(
                    "INSERT INTO oauth_clients VALUES (?,?,?)",
                    (client_info.client_id, data, int(time.time())),
                )
        # The SDK errors are frozen dataclasses. The database context cannot attach a traceback
        # to one, so an error raised inside it leaves as FrozenInstanceError. Raise after it.
        if full:
            raise RegistrationError("invalid_client_metadata", "Too many registered OAuth clients.")

    async def authorize(self, client, params):
        if params.resource != self.resource:
            raise AuthorizeError("invalid_target", "Use the exact MCP endpoint as the resource.")
        if not re.fullmatch(r"[A-Za-z0-9_-]{43}", params.code_challenge):
            raise AuthorizeError("invalid_request", "A valid S256 PKCE challenge is required.")
        scopes = params.scopes or [READ]
        if READ not in scopes or not set(scopes) <= set(SCOPES):
            raise AuthorizeError(
                "invalid_scope", "Request mace:read and optionally mace:write and mace:vault."
            )
        if len(params.state or "") > 2048:
            raise AuthorizeError("invalid_request", "State is too large.")
        request_id = secrets.token_urlsafe(32)
        data = {"client_id": client.client_id, "params": params.model_dump(mode="json")}
        data["params"]["scopes"] = scopes
        with self.store.sql() as db:
            self._cleanup(db)
            # A client's own older requests make room first, so one client cannot fill the table.
            db.execute(
                """DELETE FROM oauth_requests WHERE hash IN (SELECT hash FROM oauth_requests
                WHERE json_extract(data,'$.client_id')=? ORDER BY expires DESC, rowid DESC LIMIT -1 OFFSET ?)""",
                (client.client_id, PENDING_PER_CLIENT - 1),
            )
            # Then the oldest pending approvals, but never one requested in the last few minutes:
            # the owner may be about to approve it.
            excess = db.execute("SELECT count(*) FROM oauth_requests").fetchone()[0] - MAX_PENDING + 1
            if excess > 0:
                db.execute(
                    "DELETE FROM oauth_requests WHERE hash IN (SELECT hash FROM oauth_requests "
                    "WHERE expires < ? ORDER BY expires, rowid LIMIT ?)",
                    (int(time.time()) + 600 - IN_FLIGHT_SECONDS, excess),
                )
            full = db.execute("SELECT count(*) FROM oauth_requests").fetchone()[0] >= MAX_PENDING
            if not full:
                db.execute(
                    "INSERT INTO oauth_requests VALUES (?,?,?)",
                    (hashed(request_id), dumps(data), int(time.time()) + 600),
                )
        # The SDK errors are frozen dataclasses: raise after the database context.
        if full:
            raise AuthorizeError("temporarily_unavailable", "Too many pending approvals. Try again later.")
        return self.origin + "/?oauth_request=" + request_id

    def _request(self, db, request_id):
        row = db.execute(
            "SELECT data FROM oauth_requests WHERE hash=? AND expires > ?", (hashed(request_id), time.time())
        ).fetchone()
        if not row:
            raise MaceError(
                "AUTH_REQUIRED", "This approval has expired or was already used. Reconnect the agent.", 410
            )
        data = json.loads(row["data"])
        if data["params"]["resource"] != self.resource:
            raise MaceError("AUTH_REQUIRED", "MACE's endpoint changed. Reconnect the agent.", 410)
        return data

    def request(self, request_id):
        with self.store.sql() as db:
            data = self._request(db, request_id)
            client = json.loads(
                db.execute("SELECT data FROM oauth_clients WHERE id=?", (data["client_id"],)).fetchone()[0]
            )
        return {
            "client_name": clean_name(client.get("client_name")) or "Unnamed MCP client",
            "client_id": data["client_id"],
            "redirect_uri": data["params"]["redirect_uri"],
            "requested_scopes": data["params"]["scopes"],
        }

    def pending(self):
        """Agent connections waiting for the owner's approval, soonest to expire first.

        Request IDs are stored only as hashes, so the list cannot open an approval: the agent's
        login flow opened the approval page itself.
        """
        with self.store.sql() as db:
            rows = db.execute(
                """SELECT r.data, r.expires, c.data AS client FROM oauth_requests r
                LEFT JOIN oauth_clients c ON c.id = json_extract(r.data,'$.client_id')
                WHERE r.expires > ? ORDER BY r.expires""",
                (time.time(),),
            ).fetchall()
        items = []
        for row in rows:
            data, client = json.loads(row["data"]), json.loads(row["client"] or "{}")
            items.append(
                {
                    "client_id": data["client_id"],
                    "client_name": clean_name(client.get("client_name")) or "Unnamed MCP client",
                    "requested_scopes": data["params"]["scopes"],
                    "expires_at": datetime.fromtimestamp(row["expires"], timezone.utc)
                    .isoformat()
                    .replace("+00:00", "Z"),
                    "expires_in": max(0, int(row["expires"] - time.time())),
                }
            )
        return items

    def decide(self, request_id, allow, writable=False, projects=None, capabilities=None):
        """The owner's answer. `capabilities` (ingest, pages, vault) replaces `writable`, which grants
        ingest and pages; each needs the OAuth scope the client requested for it."""
        # Validate before the request is consumed, so a bad selection can be corrected.
        scope = self.credentials.scope(projects) if allow else None
        caps = (
            capabilities_list(capabilities)
            if capabilities is not None
            else (sorted(WRITE_CAPABILITIES) if writable else [])
        )
        with self.store.sql() as db:
            data = self._request(db, request_id)
            params = data["params"]
            for oauth_scope, granted in SCOPE_CAPABILITIES.items():
                if set(granted) & set(caps) and oauth_scope not in params["scopes"]:
                    raise MaceError(
                        "FORBIDDEN",
                        "This client did not request write access."
                        if oauth_scope == WRITE
                        else "This client did not request vault access.",
                        403,
                    )
            db.execute("DELETE FROM oauth_requests WHERE hash=?", (hashed(request_id),))
            if not allow:
                return {
                    "redirect_uri": construct_redirect_uri(
                        params["redirect_uri"], error="access_denied", state=params["state"], iss=self.issuer
                    )
                }
            client = json.loads(
                db.execute("SELECT data FROM oauth_clients WHERE id=?", (data["client_id"],)).fetchone()[0]
            )
            grant_id = "oauth-" + secrets.token_hex(12)
            scopes = [READ] + [s for s, granted in SCOPE_CAPABILITIES.items() if set(granted) & set(caps)]
            label = clean_name(client.get("client_name")) or "OAuth MCP client"
            db.execute(
                """INSERT INTO clients(id,label,hash,writable,created,projects,capabilities,direct_publish)
                VALUES (?,?,?,?,?,?,?,0)""",
                (
                    grant_id,
                    label,
                    hashed(secrets.token_urlsafe(40)),
                    bool(WRITE_CAPABILITIES.intersection(caps)),
                    now(),
                    scope,
                    dumps(caps),
                ),
            )
            db.execute(
                "INSERT INTO oauth_grants(id,client,resource,scopes) VALUES (?,?,?,?)",
                (grant_id, data["client_id"], self.resource, dumps(scopes)),
            )
            code = secrets.token_urlsafe(32)
            code_data = {
                **params,
                "scopes": scopes,
                "client_id": data["client_id"],
                "grant_id": grant_id,
                "expires_at": int(time.time()) + 120,
                "subject": "owner",
            }
            db.execute(
                "INSERT INTO oauth_codes VALUES (?,?,?,?)",
                (
                    hashed(code),
                    grant_id,
                    dumps(code_data),
                    code_data["expires_at"],
                ),
            )
        audit.record(
            self.store,
            "connection.create",
            client_id=grant_id,
            label=label,
            detail={
                "method": "oauth",
                "capabilities": caps,
                "projects": "all" if scope is None else len(json.loads(scope)),
            },
        )
        return {
            "redirect_uri": construct_redirect_uri(
                params["redirect_uri"], code=code, state=params["state"], iss=self.issuer
            )
        }

    async def load_authorization_code(self, client, authorization_code):
        with self.store.sql() as db:
            row = db.execute(
                """SELECT c.data FROM oauth_codes c JOIN clients g ON c.grant_id=g.id
                WHERE c.hash=? AND c.expires>? AND g.revoked=0""",
                (hashed(authorization_code), time.time()),
            ).fetchone()
        if not row:
            return None
        code = GrantCode(code=authorization_code, **json.loads(row["data"]))
        return code if code.client_id == client.client_id and code.resource == self.resource else None

    def _issue(self, db, client, grant_id, scopes):
        self._cleanup(db)
        access = "mace_at_" + secrets.token_urlsafe(40)
        refresh = "mace_rt_" + secrets.token_urlsafe(40) if "refresh_token" in client.grant_types else None
        timestamp = int(time.time())
        for value, kind, lifetime in (
            (access, "access", ACCESS_SECONDS),
            (refresh, "refresh", REFRESH_SECONDS),
        ):
            if value:
                db.execute(
                    "INSERT INTO oauth_tokens(hash,kind,grant_id,scopes,expires) VALUES (?,?,?,?,?)",
                    (
                        hashed(value),
                        kind,
                        grant_id,
                        dumps(scopes),
                        timestamp + lifetime,
                    ),
                )
        return OAuthToken(
            access_token=access,
            token_type="Bearer",
            expires_in=ACCESS_SECONDS,
            refresh_token=refresh,
            scope=" ".join(scopes),
        )

    async def exchange_authorization_code(self, client, authorization_code):
        with self.store.sql() as db:
            deleted = db.execute(
                "DELETE FROM oauth_codes WHERE hash=? AND expires>?",
                (
                    hashed(authorization_code.code),
                    time.time(),
                ),
            ).rowcount
            live = db.execute(
                "SELECT revoked FROM clients WHERE id=?", (authorization_code.grant_id,)
            ).fetchone()
            valid = deleted and live and not live["revoked"]
            if valid:
                tokens = self._issue(db, client, authorization_code.grant_id, authorization_code.scopes)
        if not valid:
            raise TokenError("invalid_grant", "Authorization code is no longer valid.")
        return tokens

    def _token(self, token, kind):
        if len(token) > 512:
            return None
        with self.store.sql() as db:
            row = db.execute(
                """SELECT t.*,g.client,g.scopes AS grant_scopes,c.id,c.label,c.writable,c.projects,c.capabilities,c.direct_publish
                FROM oauth_tokens t
                JOIN oauth_grants g ON t.grant_id=g.id JOIN clients c ON c.id=g.id
                WHERE t.hash=? AND t.kind=? AND t.expires>? AND c.revoked=0 AND g.resource=?""",
                (hashed(token), kind, time.time(), self.resource),
            ).fetchone()
        return dict(row) if row else None

    async def load_refresh_token(self, client, refresh_token):
        row = self._token(refresh_token, "refresh")
        if not row or row["client"] != client.client_id:
            return None
        return GrantRefresh(
            token=refresh_token,
            client_id=client.client_id,
            grant_id=row["grant_id"],
            scopes=json.loads(row["scopes"]),
            expires_at=row["expires"],
            resource=self.resource,
            subject="owner",
        )

    async def exchange_refresh_token(self, client, refresh_token, scopes):
        if READ not in scopes:
            raise TokenError("invalid_scope", "mace:read is required.")
        with self.store.sql() as db:
            row = db.execute(
                """SELECT t.used,c.revoked FROM oauth_tokens t JOIN clients c ON t.grant_id=c.id
                WHERE t.hash=? AND t.expires>?""",
                (hashed(refresh_token.token), time.time()),
            ).fetchone()
            valid = bool(row) and not row["revoked"]
            replayed = valid and bool(row["used"])
            if replayed:
                db.execute("UPDATE clients SET revoked=1 WHERE id=?", (refresh_token.grant_id,))
            elif valid:
                db.execute("UPDATE oauth_tokens SET used=1 WHERE hash=?", (hashed(refresh_token.token),))
                tokens = self._issue(db, client, refresh_token.grant_id, scopes)
        if not valid:
            raise TokenError("invalid_grant", "Refresh token is no longer valid.")
        if replayed:
            raise TokenError("invalid_grant", "Refresh token was reused. Reconnect the agent.")
        return tokens

    async def load_access_token(self, token):
        row = self._token(token, "access")
        if row:
            return AccessToken(
                token=token,
                client_id=row["client"],
                scopes=json.loads(row["scopes"]),
                expires_at=row["expires"],
                resource=self.resource,
                subject="owner",
            )
        try:
            principal = self.credentials.client(token)
        except MaceError:
            return None
        return AccessToken(
            token=token,
            client_id=principal.id,
            scopes=[READ]
            + [s for s, granted in SCOPE_CAPABILITIES.items() if set(granted) & principal.capabilities],
            resource=self.resource,
            subject="owner",
        )

    async def verify_token(self, token):
        return await self.load_access_token(token)

    def principal(self, token):
        row = self._token(token, "access")
        if row:
            granted = json.loads(row["grant_scopes"]) if row["grant_scopes"] else None
            return principal_of(row, json.loads(row["scopes"]), granted)
        return self.credentials.client(token)

    async def revoke_token(self, token):
        for kind in ("access", "refresh"):
            row = self._token(token.token, kind)
            if row:
                self.credentials.revoke(row["grant_id"])
                return

    async def token_endpoint(self, request):
        form = await request.form()
        resource = form.get("resource")
        if (
            form.get("grant_type") == "authorization_code" or resource is not None
        ) and resource != self.resource:
            return JSONResponse(
                {"error": "invalid_target", "error_description": "Use the exact MCP resource URL."},
                status_code=400,
            )
        if form.get("grant_type") == "authorization_code" and not re.fullmatch(
            r"[A-Za-z0-9._~-]{43,128}", str(form.get("code_verifier", ""))
        ):
            return JSONResponse(
                {"error": "invalid_grant", "error_description": "Invalid PKCE verifier."}, status_code=400
            )
        return await TokenHandler(self, ClientAuthenticator(self)).handle(request)

    async def revoke_endpoint(self, request):
        try:
            client = await ClientAuthenticator(self).authenticate_request(request)
        except AuthenticationError:
            return JSONResponse({"error": "invalid_client"}, status_code=401)
        form = await request.form()
        value = form.get("token")
        if not isinstance(value, str):
            return JSONResponse({"error": "invalid_request"}, status_code=400)
        for kind in ("access", "refresh"):
            row = self._token(value, kind)
            if row and row["client"] == client.client_id:
                self.credentials.revoke(row["grant_id"])
        return JSONResponse({})

    async def metadata(self, request):
        data = build_metadata(AnyHttpUrl(self.origin), None, self.registration, self.revocation).model_dump(
            mode="json", exclude_none=True
        )
        data["token_endpoint_auth_methods_supported"] = ["none", "client_secret_post", "client_secret_basic"]
        data["revocation_endpoint_auth_methods_supported"] = data["token_endpoint_auth_methods_supported"]
        data["authorization_response_iss_parameter_supported"] = True
        return JSONResponse(data)

    async def authorization_endpoint(self, request):
        response = await AuthorizationHandler(self).handle(request)
        location = response.headers.get("location", "")
        if location and not location.startswith(self.origin + "/?oauth_request="):
            response.headers["location"] = construct_redirect_uri(location, iss=self.issuer)
        return response

    def routes(self):
        routes = create_auth_routes(
            self,
            AnyHttpUrl(self.origin),
            client_registration_options=self.registration,
            revocation_options=self.revocation,
        )
        handlers = {
            "/authorize": self.authorization_endpoint,
            "/token": self.token_endpoint,
            "/revoke": self.revoke_endpoint,
            "/.well-known/oauth-authorization-server": self.metadata,
        }
        for route in routes:
            if route.path in handlers:
                route.app = request_response(handlers[route.path])
            if route.path in ("/register", "/authorize"):
                route.app = self.limited(route.path, route.app)
        protected = create_protected_resource_routes(
            AnyHttpUrl(self.resource),
            [AnyHttpUrl(self.origin)],
            scopes_supported=SCOPES,
            resource_name="MACE",
        )
        routes.extend(protected)
        routes.append(Route("/.well-known/oauth-protected-resource", endpoint=protected[0].app))
        return routes
