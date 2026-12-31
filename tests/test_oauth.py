import base64
import hashlib
import json
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from mace.api import create_app
from mace.oauth import ACCESS_SECONDS, READ, WRITE, hashed

ORIGIN = "http://127.0.0.1:7820"
RESOURCE = ORIGIN + "/mcp"
CALLBACK = "http://127.0.0.1:9876/callback"
VERIFIER = "test-verifier-with-enough-entropy-for-the-PKCE-format-check-123"
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).decode().rstrip("=")


def register(client, **changes):
    response = client.post(
        "/register",
        json={
            "client_name": "Test agent",
            "redirect_uris": [CALLBACK],
            "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            **changes,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def begin(client, app, **changes):
    response = client.get(
        "/authorize",
        params={
            "client_id": app["client_id"],
            "redirect_uri": CALLBACK,
            "response_type": "code",
            "code_challenge": CHALLENGE,
            "code_challenge_method": "S256",
            "state": "keep-this-state",
            "resource": RESOURCE,
            "scope": READ + " " + WRITE,
            **changes,
        },
        follow_redirects=False,
    )
    assert response.status_code == 302, response.text
    assert response.headers["location"].startswith(ORIGIN + "/?oauth_request="), response.text
    return parse_qs(urlsplit(response.headers["location"]).query)["oauth_request"][0]


def approve(client, request_id, writable=False, **decision):
    response = client.post(
        "/api/oauth/requests/" + request_id, json={"allow": True, "writable": writable, **decision}
    )
    assert response.status_code == 200, response.text
    params = parse_qs(urlsplit(response.json()["redirect_uri"]).query)
    assert params["state"] == ["keep-this-state"]
    assert params["iss"] == [ORIGIN + "/"]
    return params["code"][0]


def exchange(client, app, code, **changes):
    return client.post(
        "/token",
        data={
            "grant_type": "authorization_code",
            "client_id": app["client_id"],
            "code": code,
            "redirect_uri": CALLBACK,
            "code_verifier": VERIFIER,
            "resource": RESOURCE,
            **changes,
        },
    )


def refresh(client, app, token, **changes):
    return client.post(
        "/token",
        data={
            "grant_type": "refresh_token",
            "client_id": app["client_id"],
            "refresh_token": token,
            "resource": RESOURCE,
            **changes,
        },
    )


def call(client, token, name="list_projects", arguments=None):
    return client.post(
        "/mcp",
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-11-25",
        },
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        },
    )


def test_discovery_and_existing_token_compatibility(client):
    challenge = client.post("/mcp", json={})
    assert challenge.status_code == 401
    assert "resource_metadata=" in challenge.headers["www-authenticate"]
    resource = client.get("/.well-known/oauth-protected-resource/mcp").json()
    assert resource["resource"] == RESOURCE
    assert resource["authorization_servers"] == [ORIGIN + "/"]
    assert resource["scopes_supported"] == [READ, WRITE, "mace:vault"]
    assert client.get("/.well-known/oauth-protected-resource").json() == resource
    metadata = client.get("/.well-known/oauth-authorization-server").json()
    assert metadata["issuer"] == ORIGIN + "/"
    assert metadata["code_challenge_methods_supported"] == ["S256"]
    assert "none" in metadata["token_endpoint_auth_methods_supported"]
    assert metadata["registration_endpoint"] == ORIGIN + "/register"
    manual = client.post("/api/clients", json={"label": "Existing client"}).json()
    assert not call(client, manual["token"]).json()["result"].get("isError")


@pytest.mark.parametrize("writable", [False, True])
def test_browser_approval_scopes_tokens_and_owner_revocation(client, writable):
    app = register(client)
    request_id = begin(client, app)
    consent = client.get("/api/oauth/requests/" + request_id).json()
    assert consent["client_name"] == "Test agent"
    assert consent["requested_scopes"] == [READ, WRITE]
    code = approve(client, request_id, writable)
    assert client.get("/api/oauth/requests/" + request_id).status_code == 410
    response = exchange(client, app, code)
    assert response.status_code == 200, response.text
    tokens = response.json()
    assert tokens["expires_in"] == ACCESS_SECONDS
    assert tokens["scope"].split() == ([READ, WRITE] if writable else [READ])
    assert call(client, tokens["access_token"]).status_code == 200
    project = client.post("/api/projects", json={"name": "OAuth"}).json()["id"]
    write = call(
        client,
        tokens["access_token"],
        "create_page",
        {
            "project_id": project,
            "concept_id": "concepts/checklist",
            "idempotency_key": "oauth-write",
            "markdown": "---\ntype: Concept\nsources:\n- resource: https://example.com\n---\nEvidence.",
        },
    ).json()["result"]
    assert bool(write.get("isError")) == (not writable), write
    clients = client.get("/api/clients").json()["items"]
    grant = next(c for c in clients if c["method"] == "oauth")
    assert grant["writable"] == writable
    assert tokens["access_token"] not in json.dumps(clients)
    store = client.app.state.store
    with store.sql() as db:
        saved = " ".join(
            str(tuple(row))
            for table in ("oauth_codes", "oauth_tokens", "oauth_requests")
            for row in db.execute("SELECT * FROM " + table)
        )
    assert code not in saved and tokens["access_token"] not in saved and tokens["refresh_token"] not in saved
    client.delete("/api/clients/" + grant["id"])
    assert call(client, tokens["access_token"]).status_code == 401
    assert refresh(client, app, tokens["refresh_token"]).json()["error"] == "invalid_grant"


def test_consent_requires_pairing_csrf_and_explicit_decision(client):
    app = register(client)
    request_id = begin(client, app)
    path = "/api/oauth/requests/" + request_id
    assert client.post(path, json={"allow": True}, headers={"X-Mace-CSRF": "wrong"}).status_code == 403
    assert (
        client.post(path, json={"allow": True}, headers={"Origin": "https://attacker.example"}).status_code
        == 403
    )
    assert client.get("/api/clients").json()["items"] == []
    denied = client.post(path, json={"allow": False}).json()
    params = parse_qs(urlsplit(denied["redirect_uri"]).query)
    assert params["error"] == ["access_denied"] and params["state"] == ["keep-this-state"]
    assert client.post(path, json={"allow": True}).status_code == 410
    request_id = begin(client, app)
    client.post("/api/logout")
    assert client.get("/api/oauth/requests/" + request_id).status_code == 401
    assert client.post("/api/oauth/requests/" + request_id, json={"allow": True}).status_code == 401


@pytest.mark.parametrize(
    "field,value",
    [
        ("code_verifier", "wrong-but-valid-length-verifier-that-is-not-the-original-123"),
        ("code_verifier", "short"),
        ("redirect_uri", "https://attacker.example/callback"),
        ("resource", "https://attacker.example/mcp"),
    ],
)
def test_exchange_rejects_pkce_redirect_and_resource_changes(client, field, value):
    app = register(client)
    code = approve(client, begin(client, app))
    assert exchange(client, app, code, **{field: value}).status_code == 400
    assert exchange(client, app, code).status_code == 200
    assert exchange(client, app, code).json()["error"] == "invalid_grant"


def test_refresh_rotation_downscoping_replay_and_client_binding(client):
    app = register(client)
    code = approve(client, begin(client, app), writable=True)
    other = register(client, client_name="Another client")
    assert exchange(client, other, code).json()["error"] == "invalid_grant"
    tokens = exchange(client, app, code).json()
    assert refresh(client, other, tokens["refresh_token"]).json()["error"] == "invalid_grant"
    assert (
        refresh(client, app, tokens["refresh_token"], resource="https://wrong.example/mcp").status_code == 400
    )
    rotated = refresh(client, app, tokens["refresh_token"], scope=READ).json()
    assert rotated["refresh_token"] != tokens["refresh_token"]
    assert rotated["scope"] == READ
    assert call(client, rotated["access_token"]).status_code == 200
    assert (
        refresh(client, app, rotated["refresh_token"], scope=READ + " " + WRITE).json()["error"]
        == "invalid_scope"
    )
    assert refresh(client, app, tokens["refresh_token"]).json()["error"] == "invalid_grant"
    assert call(client, rotated["access_token"]).status_code == 401


def test_messages_between_agents_need_the_write_scope(client):
    project = client.post("/api/projects", json={"name": "Messages"}).json()["id"]
    app = register(client)
    reading = client.post(
        "/api/oauth/requests/" + begin(client, app, scope=READ),
        json={"allow": True, "capabilities": ["messages"]},
    )
    assert reading.status_code == 403
    code = approve(client, begin(client, app), capabilities=["messages"])
    tokens = exchange(client, app, code).json()
    assert tokens["scope"] == READ + " " + WRITE
    open_inbox = ("open_inbox", {"project_id": project, "inbox": "research"})
    opened = call(client, tokens["access_token"], *open_inbox).json()["result"]
    assert opened["structuredContent"]["wake_url"].startswith(ORIGIN + "/inbox/")
    narrowed = refresh(client, app, tokens["refresh_token"], scope=READ).json()
    refused = call(client, narrowed["access_token"], *open_inbox).json()["result"]
    assert refused["structuredContent"]["error"]["code"] == "FORBIDDEN"


def test_request_code_and_access_expiry(client):
    app = register(client)
    request_id = begin(client, app)
    with client.app.state.store.sql() as db:
        db.execute("UPDATE oauth_requests SET expires=0")
    assert client.post("/api/oauth/requests/" + request_id, json={"allow": True}).status_code == 410
    code = approve(client, begin(client, app))
    with client.app.state.store.sql() as db:
        db.execute("UPDATE oauth_codes SET expires=0")
    assert exchange(client, app, code).json()["error"] == "invalid_grant"
    code = approve(client, begin(client, app))
    tokens = exchange(client, app, code).json()
    with client.app.state.store.sql() as db:
        db.execute("UPDATE oauth_tokens SET expires=0 WHERE hash=?", (hashed(tokens["access_token"]),))
    assert call(client, tokens["access_token"]).status_code == 401
    assert refresh(client, app, tokens["refresh_token"]).status_code == 200


@pytest.mark.parametrize(
    "uri",
    [
        "javascript:alert(1)",
        "file:///tmp/callback",
        "http://evil.example/callback",
        "https://user:password@example.com/callback",
        "https://example.com/callback#fragment",
        "https://example.com/callback?code=injected",
    ],
)
def test_registration_rejects_unsafe_callbacks(client, uri):
    response = client.post("/register", json={"redirect_uris": [uri], "token_endpoint_auth_method": "none"})
    assert response.status_code == 400


def test_read_only_request_cannot_gain_write_access(client):
    app = register(client, scope=READ)
    request_id = begin(client, app, scope=READ)
    response = client.post("/api/oauth/requests/" + request_id, json={"allow": True, "writable": True})
    assert response.status_code == 403
    assert exchange(client, app, approve(client, request_id)).json()["scope"] == READ


def test_secret_client_and_oauth_revocation(client):
    app = register(client, token_endpoint_auth_method="client_secret_post")
    code = approve(client, begin(client, app))
    assert exchange(client, app, code).status_code == 401
    tokens = exchange(client, app, code, client_secret=app["client_secret"]).json()
    assert (
        client.post(
            "/revoke",
            data={
                "client_id": app["client_id"],
                "client_secret": app["client_secret"],
                "token": tokens["refresh_token"],
            },
        ).status_code
        == 200
    )
    assert call(client, tokens["access_token"]).status_code == 401


@pytest.mark.parametrize("restart_port", [7820, 7822])
def test_grants_and_remembered_browser_survive_restart(tmp_path, restart_port):
    data = tmp_path / "oauth"
    app = create_app(data, start_workers=False)
    with TestClient(app, base_url=ORIGIN) as client:
        client.headers["Origin"] = ORIGIN
        response = client.post("/api/pair", json={"code": app.state.credentials.pairing_code})
        client.headers["X-Mace-CSRF"] = response.json()["csrf"]
        browser_cookie = client.cookies["mace_session"]
        registered = register(client)
        code = approve(client, begin(client, registered))
        tokens = exchange(client, registered, code).json()
    restarted = create_app(data, port=restart_port, start_workers=False)
    with TestClient(restarted, base_url=f"http://127.0.0.1:{restart_port}") as client:
        assert client.get("/api/session").status_code == 401
        client.headers["Cookie"] = "mace_session=" + browser_cookie
        client.headers["Origin"] = f"http://127.0.0.1:{restart_port}"
        client.headers["X-Mace-CSRF"] = response.json()["csrf"]
        assert client.get("/api/session").status_code == 200
        if restart_port == 7820:
            assert call(client, tokens["access_token"]).status_code == 200
            assert refresh(client, registered, tokens["refresh_token"]).status_code == 200
            grants_before = client.get("/api/clients").json()["items"]
            request_id = begin(client, registered)
            assert client.get("/api/oauth/requests/" + request_id).status_code == 200
            # The remembered owner still has to approve every new connection.
            assert client.get("/api/clients").json()["items"] == grants_before
            code = approve(client, request_id)
            assert exchange(client, registered, code).status_code == 200
        else:
            assert call(client, tokens["access_token"]).status_code == 401
            assert (
                refresh(
                    client,
                    registered,
                    tokens["refresh_token"],
                    resource=f"http://127.0.0.1:{restart_port}/mcp",
                ).json()["error"]
                == "invalid_grant"
            )


@pytest.mark.parametrize(
    "changes,error",
    [
        ({"resource": "https://wrong.example/mcp"}, "invalid_target"),
        ({"code_challenge": "short"}, "invalid_request"),
        ({"code_challenge_method": "plain"}, "invalid_request"),
        ({"scope": "mace:admin"}, "invalid_scope"),
    ],
)
def test_authorization_errors_are_issuer_bound_and_do_not_grant_access(client, changes, error):
    app = register(client)
    response = client.get(
        "/authorize",
        params={
            "client_id": app["client_id"],
            "redirect_uri": CALLBACK,
            "response_type": "code",
            "code_challenge": CHALLENGE,
            "code_challenge_method": "S256",
            "state": "original-state",
            "resource": RESOURCE,
            **changes,
        },
        follow_redirects=False,
    )
    assert response.status_code == 302
    params = parse_qs(urlsplit(response.headers["location"]).query)
    assert params["error"] == [error]
    assert params["state"] == ["original-state"]
    assert params["iss"] == [ORIGIN + "/"]
    assert client.get("/api/clients").json()["items"] == []


def test_client_cannot_revoke_another_clients_tokens_and_refresh_expires(client):
    app = register(client)
    other = register(client)
    tokens = exchange(client, app, approve(client, begin(client, app))).json()
    assert (
        client.post(
            "/revoke", data={"client_id": other["client_id"], "token": tokens["refresh_token"]}
        ).status_code
        == 200
    )
    assert call(client, tokens["access_token"]).status_code == 200
    with client.app.state.store.sql() as db:
        db.execute("UPDATE oauth_tokens SET expires=0 WHERE hash=?", (hashed(tokens["refresh_token"]),))
    assert refresh(client, app, tokens["refresh_token"]).json()["error"] == "invalid_grant"


def test_unregistered_redirects_and_oversized_registration_are_rejected(client):
    app = register(client)
    response = client.get(
        "/authorize",
        params={
            "client_id": app["client_id"],
            "redirect_uri": "https://attacker.example/callback",
            "response_type": "code",
            "code_challenge": CHALLENGE,
            "resource": RESOURCE,
        },
        follow_redirects=False,
    )
    assert response.status_code == 400 and "location" not in response.headers
    response = client.post("/register", content=b"x" * 65537, headers={"Content-Type": "application/json"})
    assert response.status_code == 413


def test_owner_limits_an_oauth_grant_to_selected_projects(client):
    allowed, other = (
        client.post("/api/projects", json={"name": name}).json()["id"] for name in ("Client A", "Client B")
    )
    app = register(client)
    request_id = begin(client, app, scope=f"{READ} {WRITE}")
    path = "/api/oauth/requests/" + request_id
    # A bad selection is refused before the approval is consumed.
    for bad, status in (([], 400), (["00000000-0000-4000-8000-000000000000"], 404)):
        refused = client.post(path, json={"allow": True, "writable": True, "projects": bad})
        assert refused.status_code == status
    assert client.get(path).status_code == 200
    tokens = exchange(client, app, approve(client, request_id, True, projects=[allowed])).json()

    def reach(token):
        listed = call(client, token).json()["result"]["structuredContent"]["items"]
        hidden = call(client, token, "get_project", {"project_id": other}).json()["result"]
        return [p["id"] for p in listed], hidden

    ids, hidden = reach(tokens["access_token"])
    assert ids == [allowed]
    assert hidden["isError"] and hidden["structuredContent"]["error"]["code"] == "PROJECT_NOT_FOUND"
    resource = client.post(
        "/mcp",
        headers={
            "Authorization": "Bearer " + tokens["access_token"],
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-11-25",
        },
        json={
            "jsonrpc": "2.0",
            "id": 2,
            "method": "resources/read",
            "params": {"uri": f"mace://projects/{other}/index"},
        },
    ).json()
    assert "result" not in resource and "Knowledge index" not in str(resource)
    # The scope belongs to the grant: a refreshed token cannot widen it.
    renewed = refresh(client, app, tokens["refresh_token"]).json()
    assert reach(renewed["access_token"])[0] == [allowed]
    grant = next(c for c in client.get("/api/clients").json()["items"] if c["method"] == "oauth")
    assert grant["projects"] == [allowed]
    assert client.patch("/api/clients/" + grant["id"], json={"projects": [other]}).status_code == 200
    assert reach(renewed["access_token"])[0] == [other]
