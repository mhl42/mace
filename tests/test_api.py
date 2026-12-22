import pytest

from mace.errors import MaceError
from mace.fetch import public_ip, validate_url


def test_pairing_origin_csrf_and_settings(client):
    app = client.app
    assert client.get("/api/session").status_code == 200
    assert client.post("/api/projects", json={"name": "X"}, headers={"X-Mace-CSRF": "bad"}).status_code == 403
    assert client.get("/api/projects", headers={"Origin": "https://evil.test"}).status_code == 403
    assert client.get("/api/projects", headers={"Host": "evil.test:7820"}).status_code == 403
    assert client.post("/api/pair", json={"code": "bad"}).status_code == 401
    result = client.put(
        "/api/settings", json={"api_key": "sk-sensitive-secret-value", "model": "configured-model"}
    )
    assert result.status_code == 200
    assert "sk-sensitive" not in result.text
    assert result.json()["key_suffix"] == "alue"
    assert (app.state.store.root / "secrets.json").stat().st_mode & 0o777 == 0o600
    malformed = client.put("/api/settings", json={"api_key": {"secret": "do-not-echo"}})
    assert malformed.status_code == 422
    assert "do-not-echo" not in malformed.text
    assert not client.put("/api/settings", json={"remove_key": True}).json()["key_configured"]
    assert client.post("/api/logout").status_code == 200
    assert client.get("/api/projects").status_code == 401


def test_api_edit_export_restore(client, markdown):
    p = client.post("/api/projects", json={"name": "UI project"}).json()["id"]
    url = f"/api/projects/{p}"
    saved = client.post(url + "/pages", json={"concept_id": "concepts/start", "markdown": markdown})
    assert saved.status_code == 200, saved.text
    rev = saved.json()["revision"]
    assert (
        client.put(
            url + "/pages",
            json={"concept_id": "concepts/start", "markdown": markdown, "expected_revision": "bad"},
        ).status_code
        == 409
    )
    assert (
        client.get(url + "/search", params={"query": "staging"}).json()["items"][0]["concept_id"]
        == "concepts/start"
    )
    archive = client.get(url + "/export?full=true")
    assert archive.status_code == 200
    restored = client.post("/api/import", files={"file": ("project.zip", archive.content, "application/zip")})
    assert restored.status_code == 200, restored.text
    assert restored.json()["project"]["id"] != p
    assert client.get(url + "/page", params={"concept_id": "concepts/start"}).json()["revision"] == rev
    # History is operational state of this installation: an archive does not carry it.
    imported = f"/api/projects/{restored.json()['project']['id']}"
    for base, message in ((url, "Create concepts/start"), (imported, "Import project")):
        items = client.get(base + "/history", params={"concept_id": "concepts/start"}).json()["items"]
        assert [i["message"] for i in items] == [message]


def test_a_cursor_that_sqlite_cannot_hold_is_refused(client, markdown):
    app = client.app
    p = client.post("/api/projects", json={"name": "Cursors"}).json()["id"]
    url = f"/api/projects/{p}"
    for name in ("one", "two"):
        app.state.store.write_page(p, f"concepts/{name}", markdown, None, create=True)
        app.state.jobs.enqueue(p, "human:owner", name + ".txt", name.encode())
        token = client.post("/api/clients", json={"label": name}).json()["token"]
    listings = (("/api/audit", {}), (url + "/jobs", {}), (url + "/search", {"query": "staging"}))
    for path, query in listings:
        # A cursor that the listing returned still pages to the end.
        first = client.get(path, params={**query, "limit": 1}).json()
        rest = client.get(path, params={**query, "limit": 1, "cursor": first["next_cursor"]}).json()
        assert len(first["items"]) == len(rest["items"]) == 1 and rest["next_cursor"] is None, path
        # SQLite holds integers below 2**63. A cursor beyond them answered HTTP 500.
        for cursor in (2**63, 2**64, 10**30):
            refused = client.get(path, params={**query, "cursor": str(cursor)})
            assert refused.status_code == 400, (path, cursor)
            assert refused.json()["error"] == {"code": "VALIDATION_ERROR", "message": "Invalid cursor."}
        assert client.get(path, params={**query, "cursor": str(2**63 - 1)}).status_code == 200, path
    assert client.get("/api/audit", params={"cursor": str(-(2**63) - 1)}).status_code == 400
    assert client.get("/api/audit", params={"cursor": str(-(2**63))}).json()["items"] == []
    # An agent's tools reach the same listings.
    agent = app.state.credentials.client(token)
    for tool, arguments in (("list_jobs", {}), ("search", {"query": "staging"})):
        with pytest.raises(MaceError, match="Invalid cursor"):
            app.state.service.call(tool, agent, project_id=p, cursor=str(2**63), **arguments)


def test_client_capability_and_revocation(client, markdown):
    p = client.post("/api/projects", json={"name": "Token test"}).json()["id"]
    c = client.post("/api/clients", json={"label": "Reader"}).json()
    assert not c["writable"]
    principal = client.app.state.credentials.client(c["token"])
    with pytest.raises(MaceError, match="pages capability"):
        client.app.state.service.call(
            "create_page",
            principal,
            project_id=p,
            concept_id="concepts/secret",
            markdown=markdown,
            idempotency_key="x",
        )
    assert client.app.state.service.call("list_projects", principal)["items"][0]["id"] == p
    assert c["token"] not in client.get("/api/clients").text
    client.delete("/api/clients/" + c["id"])
    with pytest.raises(MaceError, match="revoked"):
        client.app.state.credentials.client(c["token"])


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.1",
        "169.254.169.254",
        "192.168.1.1",
        "::1",
        "fc00::1",
        "::ffff:8.8.8.8",
        "224.0.0.1",
        "0.0.0.0",
    ],
)
def test_nonpublic_ips(address):
    with pytest.raises(MaceError):
        public_ip(address)


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "http://localhost/a",
        "http://127.0.0.1",
        "http://169.254.169.254",
        "http://user:secret@example.com",
        "http://example.com:22",
        "https://[::1]/",
    ],
)
def test_unsafe_urls(url):
    with pytest.raises(MaceError):
        validate_url(url)


def test_mcp_modern_legacy_and_scoped_tools(client, markdown):
    p = client.app.state.store.create_project("MCP")["id"]
    client.app.state.store.write_page(p, "concepts/launch", markdown, None, create=True)
    c = client.post("/api/clients", json={"label": "MCP reader"}).json()
    headers = {
        "Authorization": "Bearer " + c["token"],
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": "2026-07-28",
    }

    def rpc(method, params=None, request_id=1):
        return client.post(
            "/mcp",
            headers={**headers, "Mcp-Method": method},
            json={"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}},
        )

    modern = rpc(
        "server/discover",
        {
            "_meta": {
                "io.modelcontextprotocol/protocolVersion": "2026-07-28",
                "io.modelcontextprotocol/clientCapabilities": {},
            }
        },
    )
    assert modern.status_code == 200, modern.text
    assert "result" in modern.json(), modern.text
    headers["MCP-Protocol-Version"] = "2025-11-25"
    legacy = rpc(
        "initialize",
        {
            "protocolVersion": "2025-11-25",
            "capabilities": {},
            "clientInfo": {"name": "legacy", "version": "1"},
        },
    )
    assert legacy.json()["result"]["protocolVersion"] == "2025-11-25", legacy.text
    listed = rpc("tools/list")
    assert {t["name"] for t in listed.json()["result"]["tools"]} >= {
        "read_page",
        "request_vault_access",
        "collect_vault_response",
    }, listed.text
    page = rpc(
        "tools/call", {"name": "read_page", "arguments": {"project_id": p, "concept_id": "concepts/launch"}}
    )
    assert not page.json()["result"].get("isError"), page.text
    assert "staging" in page.text
    denied = rpc(
        "tools/call",
        {
            "name": "ingest_text",
            "arguments": {
                "project_id": p,
                "title": "Denied",
                "text": "Denied content",
                "idempotency_key": "deny",
            },
        },
    )
    assert denied.json()["result"]["isError"], denied.text
    assert "FORBIDDEN" in denied.text
    resource = rpc("resources/read", {"uri": f"mace://projects/{p}/pages/concepts/launch"})
    assert "staging" in resource.text, resource.text
    client.delete("/api/clients/" + c["id"])
    assert rpc("tools/list").status_code == 401
