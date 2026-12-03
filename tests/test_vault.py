import base64
import copy
import json
import stat
from concurrent.futures import ThreadPoolExecutor

import pytest

from mace.auth import OWNER
from mace.errors import MaceError
from mace.vault import MAX_FIELDS, Vault


def encoded(n):
    return base64.b64encode(bytes(n)).decode()


@pytest.fixture
def envelope():
    def blob(n):
        return {"iv": encoded(12), "data": encoded(n)}

    return {
        "version": 1,
        "id": "a" * 32,
        "kdf": "argon2id-64m-t3-p4",
        "salt": encoded(16),
        "password": blob(48),
        "recovery": blob(48),
        "catalog": blob(32),
        "documents": {"b" * 32: blob(80)},
    }


def agent(client, label="Agent"):
    result = client.post("/api/clients", json={"label": label}).json()
    return client.app.state.credentials.client(result["token"]), result


def test_encrypted_storage_cas_and_project_export_exclusion(client, envelope):
    assert client.get("/api/vault").json() == {"envelope": None, "revision": None}
    body = {"envelope": envelope}
    saved = client.put("/api/vault", json=body)
    assert saved.status_code == 200
    revision = saved.json()["revision"]
    assert client.get("/api/vault").json() == {"envelope": envelope, "revision": revision}
    assert client.get("/api/vault").headers["cache-control"] == "no-store"
    assert client.put("/api/vault", json=body).status_code == 409
    assert client.put("/api/vault", json={**body, "expected_revision": revision}).status_code == 200
    path = client.app.state.store.root / "vault/encrypted.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    project = client.post("/api/projects", json={"name": "Public"}).json()["id"]
    import io
    import zipfile

    with zipfile.ZipFile(io.BytesIO(client.get(f"/api/projects/{project}/export?full=true").content)) as z:
        assert not any("vault" in name for name in z.namelist())
    # Reinstantiation preserves encrypted data, but never agent disclosures.
    vault = Vault(client.app.state.store)
    assert vault.read()["revision"] == revision
    assert vault.pending()["items"] == []


def test_vault_rejects_plaintext_invalid_encoding_and_unpaired_requests(client, envelope):
    invalid = copy.deepcopy(envelope)
    invalid["filename"] = "passport-secret.pdf"
    assert client.put("/api/vault", json={"envelope": invalid}).status_code == 422
    invalid = copy.deepcopy(envelope)
    invalid["catalog"]["iv"] = "!" * 16
    assert client.put("/api/vault", json={"envelope": invalid}).status_code == 400
    invalid = copy.deepcopy(envelope)
    invalid["documents"] = {"../outside": invalid["catalog"]}
    assert client.put("/api/vault", json={"envelope": invalid}).status_code == 400
    assert (
        client.put("/api/vault", json={"envelope": envelope}, headers={"X-Mace-CSRF": "wrong"}).status_code
        == 403
    )
    client.cookies.clear()
    assert client.get("/api/vault").status_code == 401


def test_damaged_storage_can_be_restored_without_losing_cas(client, envelope):
    assert client.put("/api/vault", json={"envelope": envelope}).status_code == 200
    path = client.app.state.store.root / "vault/encrypted.json"
    path.write_bytes(b"damaged encrypted snapshot")
    damaged = client.get("/api/vault").json()
    assert damaged["damaged"] and damaged["envelope"] is None and damaged["revision"]
    assert client.put("/api/vault", json={"envelope": envelope}).status_code == 409
    assert (
        client.put(
            "/api/vault", json={"envelope": envelope, "expected_revision": damaged["revision"]}
        ).status_code
        == 200
    )
    assert client.get("/api/vault").json()["envelope"] == envelope


def test_agent_disclosure_bound_to_requester_once_and_not_persisted(client):
    principal, token = agent(client)
    other, _ = agent(client, "Other")
    service = client.app.state.service
    requested = service.call("request_vault_access", principal, purpose="Fill visa form", fields=["number"])
    request_id = requested["request_id"]
    assert service.call("collect_vault_response", principal, request_id=request_id) == {"status": "pending"}
    with pytest.raises(MaceError, match="unavailable"):
        service.call("collect_vault_response", other, request_id=request_id)
    pending = client.get("/api/vault/requests").json()
    assert pending["items"][0]["client_label"] == "Agent"
    payload = {"fields": {"number": "CONFIDENTIAL-NUMBER-123"}}
    assert (
        client.post(
            f"/api/vault/requests/{request_id}",
            json={
                "allow": True,
                "epoch": pending["epoch"],
                "payload": {"fields": {"extra": "leak"}},
            },
        ).status_code
        == 400
    )
    with pytest.raises(MaceError) as rejected:
        service.call("collect_vault_response", principal, request_id=request_id)
    assert rejected.value.code == "VALIDATION_ERROR"
    request_id = service.call("request_vault_access", principal, purpose="Fill visa form", fields=["number"])[
        "request_id"
    ]
    assert (
        client.post(
            f"/api/vault/requests/{request_id}",
            json={
                "allow": True,
                "epoch": pending["epoch"],
                "payload": payload,
            },
        ).status_code
        == 200
    )
    root = client.app.state.store.root
    for path in root.rglob("*"):
        if path.is_file():
            assert b"CONFIDENTIAL-NUMBER-123" not in path.read_bytes()
    assert service.call("collect_vault_response", principal, request_id=request_id) == {
        "status": "approved",
        "payload": payload,
    }
    with pytest.raises(MaceError):
        service.call("collect_vault_response", principal, request_id=request_id)
    assert token["token"] not in json.dumps(pending)


def test_lock_expiry_revocation_denial_and_approval_races(client, monkeypatch):
    principal, token = agent(client)
    vault = client.app.state.service.vault
    clock = [1000.0]
    monkeypatch.setattr("mace.vault.time.monotonic", lambda: clock[0])

    def request():
        return vault.request(principal, "Check identity", fields=["name"])["request_id"]

    def approve(request_id):
        return vault.decide(request_id, True, epoch=vault.epoch, payload={"fields": {"name": "Jane"}})

    request_id = request()
    epoch = vault.epoch
    client.post("/api/vault/lock")
    with pytest.raises(MaceError) as stale:
        vault.decide(request_id, True, epoch=epoch, payload={"fields": {"name": "Jane"}})
    assert stale.value.code == "VAULT_CHANGED"
    with pytest.raises(MaceError) as changed:
        vault.collect(principal, request_id)
    assert changed.value.code == "VAULT_CHANGED"
    request_id = request()
    approve(request_id)
    client.post("/api/vault/lock")
    with pytest.raises(MaceError) as locked:
        vault.collect(principal, request_id)
    assert locked.value.code == "VAULT_LOCKED"
    request_id = request()
    approve(request_id)
    clock[0] += 61
    vault.prune()
    assert "payload" not in vault.requests[request_id]
    with pytest.raises(MaceError) as expired:
        vault.collect(principal, request_id)
    assert expired.value.code == "RESPONSE_EXPIRED"
    request_id = request()
    clock[0] += 301
    with pytest.raises(MaceError):
        approve(request_id)
    with pytest.raises(MaceError) as expired:
        vault.collect(principal, request_id)
    assert expired.value.code == "REQUEST_EXPIRED"
    request_id = request()
    vault.decide(request_id, False, epoch=vault.epoch)
    assert vault.collect(principal, request_id) == {"status": "denied"}
    request_id = request()
    approve(request_id)
    client.delete("/api/clients/" + token["id"])
    vault.prune()
    assert not vault.requests
    with pytest.raises(MaceError, match="revoked"):
        vault.collect(principal, request_id)


def test_concurrent_collection_delivers_once(client):
    principal, _ = agent(client)
    vault = client.app.state.service.vault
    request_id = vault.request(principal, "Read", mode="document")["request_id"]
    vault.decide(request_id, True, epoch=0, payload={"filename": "test.txt", "data_base64": encoded(10)})

    def collect():
        try:
            return vault.collect(principal, request_id)["status"]
        except MaceError:
            return "unavailable"

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: collect(), range(2))) == ["approved", "unavailable"]


def test_request_and_payload_bounds(client):
    principal, _ = agent(client)
    vault = client.app.state.service.vault
    with pytest.raises(MaceError):
        vault.request(OWNER, "Read", fields=["name"])
    for kwargs in ({"fields": []}, {"fields": ["name", "name"]}, {"mode": "all"}):
        with pytest.raises(MaceError):
            vault.request(principal, "Read", **kwargs)
    request_id = vault.request(principal, "Read", fields=["name"])["request_id"]
    with pytest.raises(MaceError, match="1 MiB"):
        vault.decide(request_id, True, epoch=0, payload={"fields": {"name": "x" * MAX_FIELDS}})
    vault.request(principal, "Read", fields=["name"])
    vault.request(principal, "Read", fields=["name"])
    with pytest.raises(MaceError, match="outstanding"):
        vault.request(principal, "Read", fields=["name"])


def test_mcp_vault_tools_use_authenticated_identity(client):
    _, token = agent(client)
    headers = {
        "Authorization": "Bearer " + token["token"],
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": "2025-11-25",
    }

    def call(name, arguments):
        response = client.post(
            "/mcp",
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            },
        )
        assert response.status_code == 200, response.text
        return response.json()["result"]

    result = call("request_vault_access", {"purpose": "Check expiry", "fields": ["expiry"]})
    assert not result.get("isError"), result
    request_id = result["structuredContent"]["request_id"]
    # An agent-delivered link cannot be told apart from a look-alike page, so none is returned.
    assert "approval_url" not in result["structuredContent"]
    assert request_id not in result["structuredContent"]["owner_action"]
    assert "http" not in result["structuredContent"]["owner_action"]
    assert (
        call("collect_vault_response", {"request_id": request_id})["structuredContent"]["status"] == "pending"
    )


def test_approval_details_require_owner_pairing_and_never_expose_payload(client):
    principal, token = agent(client)
    vault = client.app.state.service.vault
    request = vault.request(principal, "Check name", fields=["name"])
    request_id = request["request_id"]
    info = client.get(f"/api/vault/requests/{request_id}")
    assert info.status_code == 200
    assert info.json()["client_label"] == "Agent"
    assert info.json()["status"] == "pending"
    assert 0 <= info.json()["expires_in"] <= 300
    assert "no-store" in info.headers["cache-control"]
    # Merely opening the URL and reading details do not approve or consume access.
    assert vault.collect(principal, request_id) == {"status": "pending"}
    payload = {"fields": {"name": "CONFIDENTIAL-APPROVED-NAME"}}
    vault.decide(request_id, True, epoch=vault.epoch, payload=payload)
    approved = client.get(f"/api/vault/requests/{request_id}")
    assert approved.json()["status"] == "approved"
    assert "CONFIDENTIAL-APPROVED-NAME" not in approved.text
    assert "payload" not in approved.json() and "payload_size" not in approved.json()
    assert vault.collect(principal, request_id)["payload"] == payload
    assert client.get(f"/api/vault/requests/{request_id}").status_code == 404
    client.cookies.clear()
    assert (
        client.get(
            f"/api/vault/requests/{request_id}", headers={"Authorization": "Bearer " + token["token"]}
        ).status_code
        == 401
    )


def test_expired_and_revoked_approval_links_fail_closed(client, monkeypatch):
    principal, token = agent(client)
    vault = client.app.state.service.vault
    clock = [1000.0]
    monkeypatch.setattr("mace.vault.time.monotonic", lambda: clock[0])
    request_id = vault.request(principal, "Check name", fields=["name"])["request_id"]
    clock[0] += 301
    expired = client.get(f"/api/vault/requests/{request_id}").json()
    assert expired["status"] == "failed"
    assert expired["error"]["code"] == "REQUEST_EXPIRED"
    assert (
        client.post(
            f"/api/vault/requests/{request_id}",
            json={"allow": True, "epoch": vault.epoch, "payload": {"fields": {"name": "Jane"}}},
        ).status_code
        == 404
    )
    client.delete("/api/clients/" + token["id"])
    assert client.get(f"/api/vault/requests/{request_id}").status_code == 404


def test_scoped_approval_lock_preserves_other_approvals_and_epoch(client):
    principal, _ = agent(client)
    vault = client.app.state.service.vault
    active = vault.request(principal, "Name", fields=["name"])["request_id"]
    other = vault.request(principal, "Name", fields=["name"])["request_id"]
    payload = {"fields": {"name": "Jane"}}
    for request_id in (active, other):
        vault.decide(request_id, True, epoch=vault.epoch, payload=payload)
    epoch = vault.epoch
    response = client.post("/api/vault/lock", json={"request_id": active, "request_only": True})
    assert response.status_code == 200
    assert vault.epoch == epoch
    with pytest.raises(MaceError) as locked:
        vault.collect(principal, active)
    assert locked.value.code == "VAULT_LOCKED"
    assert vault.collect(principal, other)["payload"] == payload
    assert client.post("/api/vault/lock", json={"request_only": True}).status_code == 400


def test_large_document_delivery_and_oversize_failure(client):
    principal, _ = agent(client)
    vault = client.app.state.service.vault
    request_id = vault.request(principal, "Attach scan", mode="document")["request_id"]
    payload = {"filename": "scan.pdf", "data_base64": encoded(20 * 1024 * 1024)}
    vault.decide(request_id, True, epoch=vault.epoch, payload=payload)
    assert vault.collect(principal, request_id)["payload"] == payload
    request_id = vault.request(principal, "Attach scan", mode="document")["request_id"]
    with pytest.raises(MaceError) as failure:
        vault.decide(
            request_id,
            True,
            epoch=vault.epoch,
            payload={
                "filename": "scan.pdf",
                "data_base64": encoded(20 * 1024 * 1024 + 1),
            },
        )
    assert failure.value.code == "FILE_TOO_LARGE"
    with pytest.raises(MaceError) as collected:
        vault.collect(principal, request_id)
    assert collected.value.code == "FILE_TOO_LARGE"


@pytest.mark.parametrize(
    "error_code",
    ["FILE_TOO_LARGE", "DECRYPTION_FAILED", "DOCUMENT_UNAVAILABLE", "FIELDS_UNAVAILABLE", "DELIVERY_FAILED"],
)
def test_browser_delivery_failure_reaches_mcp_agent(client, error_code):
    principal, token = agent(client)
    vault = client.app.state.service.vault
    request_id = vault.request(principal, "Attach scan", mode="document")["request_id"]
    reported = client.post(
        f"/api/vault/requests/{request_id}",
        json={
            "allow": False,
            "epoch": vault.epoch,
            "error_code": error_code,
        },
    )
    assert reported.status_code == 200, reported.text
    response = client.post(
        "/mcp",
        headers={
            "Authorization": "Bearer " + token["token"],
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-11-25",
        },
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "collect_vault_response", "arguments": {"request_id": request_id}},
        },
    )
    result = response.json()["result"]
    assert result["isError"]
    assert result["structuredContent"]["error"]["code"] == error_code
    assert result["structuredContent"]["error"]["message"]
    if error_code == "FILE_TOO_LARGE":
        assert "20 MiB" in result["structuredContent"]["error"]["message"]


def test_lock_during_browser_delivery_reports_failure_only_for_that_request(client):
    principal, _ = agent(client)
    vault = client.app.state.service.vault
    active = vault.request(principal, "Attach scan", mode="document")["request_id"]
    waiting = vault.request(principal, "Check name", fields=["name"])["request_id"]
    assert client.post("/api/vault/lock", json={"request_id": active}).status_code == 200
    with pytest.raises(MaceError) as locked:
        vault.collect(principal, active)
    assert locked.value.code == "VAULT_LOCKED"
    assert vault.collect(principal, waiting) == {"status": "pending"}


def test_large_document_crosses_browser_api_and_mcp_boundaries(client):
    principal, token = agent(client)
    vault = client.app.state.service.vault
    request = vault.request(principal, "Attach scan", mode="document")
    assert request["limits"]["max_document_bytes"] == 20 * 1024 * 1024
    payload = {"filename": "scan.pdf", "data_base64": encoded(2 * 1024 * 1024)}
    response = client.post(
        f"/api/vault/requests/{request['request_id']}",
        json={
            "allow": True,
            "epoch": vault.epoch,
            "payload": payload,
        },
    )
    assert response.status_code == 200, response.text[:200]
    result = client.post(
        "/mcp",
        headers={
            "Authorization": "Bearer " + token["token"],
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-11-25",
        },
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "collect_vault_response",
                "arguments": {"request_id": request["request_id"]},
            },
        },
    ).json()["result"]
    assert not result.get("isError")
    assert result["structuredContent"]["payload"] == payload


def test_approved_memory_budget_is_released_and_failures_expire(client, monkeypatch):
    principal, _ = agent(client)
    vault = client.app.state.service.vault
    monkeypatch.setattr("mace.vault.MAX_PENDING_BYTES", 100)
    clock = [1000.0]
    monkeypatch.setattr("mace.vault.time.monotonic", lambda: clock[0])
    payload = {"filename": "scan.pdf", "data_base64": encoded(32)}
    first = vault.request(principal, "Attach", mode="document")["request_id"]
    vault.decide(first, True, epoch=vault.epoch, payload=payload)
    second = vault.request(principal, "Attach", mode="document")["request_id"]
    with pytest.raises(MaceError) as busy:
        vault.decide(second, True, epoch=vault.epoch, payload=payload)
    assert busy.value.code == "CAPACITY_EXCEEDED"
    assert "payload" not in vault.requests[second]
    vault.collect(principal, first)
    third = vault.request(principal, "Attach", mode="document")["request_id"]
    vault.decide(third, True, epoch=vault.epoch, payload=payload)
    clock[0] += 61
    vault.prune()
    assert second not in vault.requests and "payload" not in vault.requests[third]
    clock[0] += 61
    vault.prune()
    assert not vault.requests


def test_named_vaults_legacy_storage_cas_names_and_deletion(client, envelope):
    assert client.get("/api/vaults").json()["items"] == []
    client.put("/api/vault", json={"envelope": envelope})
    assert client.get("/api/vaults").json()["items"] == [{"id": "default", "name": "Personal"}]
    created = client.post("/api/vaults", json={"name": "Work", "envelope": envelope})
    assert created.status_code == 200, created.text
    work = created.json()
    path = f"/api/vaults/{work['id']}"
    assert client.get(path).json()["name"] == "Work"
    assert client.post("/api/vaults", json={"name": " work ", "envelope": envelope}).status_code == 409
    assert client.post("/api/vaults", json={"name": " ", "envelope": envelope}).status_code == 400
    assert client.put(path, json={"envelope": envelope}).status_code == 409
    assert client.get("/api/vaults/not-an-id").status_code == 404
    renamed = client.patch(path, json={"name": "Certificates", "expected_revision": work["revision"]}).json()
    assert renamed["name"] == "Certificates"
    assert renamed["envelope"] == envelope
    assert client.delete(path, params={"expected_revision": work["revision"]}).status_code == 409
    assert Vault(client.app.state.store).list()["items"] == client.get("/api/vaults").json()["items"]
    assert client.delete(path, params={"expected_revision": renamed["revision"]}).status_code == 200
    assert client.get(path).status_code == 404
    assert client.get("/api/vaults/default").json()["envelope"] == envelope


def test_named_vault_approval_and_lock_isolation(client, envelope):
    a = client.post("/api/vaults", json={"name": "Identity", "envelope": envelope}).json()
    b = client.post("/api/vaults", json={"name": "Certificates", "envelope": envelope}).json()
    principal, _ = agent(client)
    vault = client.app.state.service.vault

    def request(name):
        return vault.request(principal, "Verify", fields=["number"], vault_name=name)["request_id"]

    def approve(request_id, target):
        return client.post(
            "/api/vault/requests/" + request_id,
            json={
                "allow": True,
                "epoch": vault.epoch,
                "vault_id": target["id"],
                "vault_epoch": target["vault_epoch"],
                "payload": {"fields": {"number": "007"}},
            },
        )

    ra, rb = request("Identity"), request("Certificates")
    assert approve(ra, a).status_code == 200
    assert approve(rb, b).status_code == 200
    client.post("/api/vault/lock", json={"vault_id": a["id"]})
    with pytest.raises(MaceError) as locked:
        vault.collect(principal, ra)
    assert locked.value.code == "VAULT_LOCKED"
    assert vault.collect(principal, rb)["payload"]["fields"]["number"] == "007"
    ra = request("Identity")
    assert approve(ra, a).status_code == 409
    with pytest.raises(MaceError):
        vault.collect(principal, ra)
    ra = request("Identity")
    assert approve(ra, b).status_code == 400
    with pytest.raises(MaceError):
        vault.collect(principal, ra)
    ra = request("Identity")
    current = client.get("/api/vaults/" + a["id"]).json()
    client.delete("/api/vaults/" + a["id"], params={"expected_revision": current["revision"]})
    with pytest.raises(MaceError) as deleted:
        vault.collect(principal, ra)
    assert deleted.value.code == "VAULT_CHANGED"


def test_mcp_import_owner_encryption_atomic_commit_and_receipt(client, envelope):
    target = client.post("/api/vaults", json={"name": "Travel", "envelope": envelope}).json()
    token = client.post("/api/clients", json={"label": "Importer", "writable": True}).json()["token"]

    def call(name, args):
        response = client.post(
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
                "params": {"name": name, "arguments": args},
            },
        )
        assert response.status_code == 200, response.text[:200]
        return response.json()["result"]

    data = base64.b64encode(b"TRANSIENT-IMPORT-DOCUMENT-PRIVATE").decode()
    args = {
        "purpose": "Store passport",
        "filename": "passport.txt",
        "data_base64": data,
        "fields": {"passport_number": "PRIVATE-IMPORT-007"},
        "vault_name": "Travel",
    }
    reader, _ = agent(client)
    with pytest.raises(MaceError, match="read-only"):
        client.app.state.service.vault.request_import(reader, **args)
    requested = call("request_vault_import", args)
    assert not requested.get("isError"), requested
    rid = requested["structuredContent"]["request_id"]
    info = client.get("/api/vault/requests/" + rid).json()
    assert info["mode"] == "import" and info["vault_id"] == target["id"]
    assert "data_base64" not in json.dumps(info)
    assert info["import_preview"]["fields"] == args["fields"]
    assert call("collect_vault_response", {"request_id": rid})["structuredContent"] == {"status": "pending"}
    assert client.get("/api/vault/requests/" + rid + "/document").json()["data_base64"] == data
    for path in client.app.state.store.root.rglob("*"):
        if path.is_file():
            assert b"PRIVATE-IMPORT-007" not in path.read_bytes()
            assert b"TRANSIENT-IMPORT-DOCUMENT-PRIVATE" not in path.read_bytes()
    decision = {
        "allow": True,
        "epoch": info["epoch"],
        "vault_id": target["id"],
        "vault_epoch": target["vault_epoch"],
        "vault_write": {"envelope": envelope, "expected_revision": target["revision"]},
    }
    assert client.post("/api/vault/requests/" + rid, json=decision).status_code == 200
    assert "import_payload" not in client.app.state.service.vault.requests[rid]
    assert client.post("/api/vault/requests/" + rid, json=decision).status_code == 404
    client.post("/api/vault/lock", json={"vault_id": target["id"]})
    receipt = call("collect_vault_response", {"request_id": rid})["structuredContent"]
    assert receipt == {"status": "approved", "payload": {"imported": True, "vault_name": "Travel"}}
    assert client.get("/api/vault/requests/" + rid + "/document").status_code == 404
    assert call("collect_vault_response", {"request_id": rid})["isError"]


def test_import_expiry_revocation_capacity_and_safe_failures(client, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr("mace.vault.time.monotonic", lambda: clock[0])
    token = client.post("/api/clients", json={"label": "Importer", "writable": True}).json()
    principal = client.app.state.credentials.client(token["token"])
    vault = client.app.state.service.vault
    args = {
        "purpose": "Store",
        "filename": "id.pdf",
        "data_base64": encoded(100),
        "fields": {"name": "CONFIDENTIAL-TEST"},
    }
    rid = vault.request_import(principal, **args)["request_id"]
    clock[0] += 301
    with pytest.raises(MaceError) as expired:
        vault.collect(principal, rid)
    assert expired.value.code == "REQUEST_EXPIRED"
    assert not vault.requests
    rid = vault.request_import(principal, **args)["request_id"]
    vault.decide(rid, False, vault.epoch, error_code="IMPORT_FAILED")
    assert "import_payload" not in vault.requests[rid]
    with pytest.raises(MaceError) as failure:
        vault.collect(principal, rid)
    assert failure.value.code == "IMPORT_FAILED"
    monkeypatch.setattr("mace.vault.MAX_PENDING_BYTES", 1)
    with pytest.raises(MaceError) as capacity:
        vault.request_import(principal, **args)
    assert capacity.value.code == "CAPACITY_EXCEEDED"
    monkeypatch.setattr("mace.vault.MAX_PENDING_BYTES", 64 * 1024 * 1024)
    rid = vault.request_import(principal, **args)["request_id"]
    client.delete("/api/clients/" + token["id"])
    vault.prune()
    assert rid not in vault.requests


def test_unknown_vault_name_is_visible_to_the_owner_only(client, envelope):
    client.post("/api/vaults", json={"name": "Identity", "envelope": envelope})
    principal, _ = agent(client)
    vault = client.app.state.service.vault
    known = vault.request(principal, "Verify", fields=["number"], vault_name="identity")
    unknown = vault.request(principal, "Verify", fields=["number"], vault_name="Finance")
    strip = lambda response: {k: v for k, v in response.items() if k != "request_id"}  # noqa: E731
    assert strip(known) == strip(unknown)
    assert vault.collect(principal, unknown["request_id"]) == vault.collect(principal, known["request_id"])
    details = client.get("/api/vault/requests/" + unknown["request_id"]).json()
    assert details["unknown_vault_name"] == "Finance" and "vault_id" not in details
    assert "unknown_vault_name" not in client.get("/api/vault/requests/" + known["request_id"]).json()
    denied = client.post(
        "/api/vault/requests/" + unknown["request_id"], json={"allow": False, "epoch": vault.epoch}
    )
    assert denied.status_code == 200
    assert vault.collect(principal, unknown["request_id"]) == {"status": "denied"}


def test_service_shows_the_approval_page_without_telling_the_agent(client, monkeypatch):
    from mace import vault as vault_module

    principal, _ = agent(client)
    vault = client.app.state.service.vault
    assert vault.opener is None  # Tests and embedders never reach the desktop.
    silent = vault.request(principal, "Verify", fields=["number"])
    opened = []
    vault.opener = opened.append
    first = vault.request(principal, "Verify", fields=["number"])
    assert opened == [f"http://127.0.0.1:7820/?vault_request={first['request_id']}"]
    # The agent cannot tell whether a page opened, and never receives the address.
    assert {**first, "request_id": ""} == {**silent, "request_id": ""}
    assert "vault_request" not in str(first)
    # A burst opens one page. The workspace lists the other requests.
    vault.request(principal, "Verify", fields=["number"])
    assert len(opened) == 1
    for request in list(vault.requests):
        vault.decide(request, False, vault.epoch)
        vault.collect(principal, request)
    monkeypatch.setattr(vault_module, "OPEN_INTERVAL", 0)

    def broken(url):
        raise OSError("no desktop")

    vault.opener = broken
    assert vault.request(principal, "Verify", fields=["number"])["status"] == "pending"


def test_owner_can_turn_off_automatic_approval_pages(client):
    assert client.get("/api/settings").json()["open_vault_requests"] is True
    saved = client.put("/api/settings", json={"open_vault_requests": False})
    assert saved.status_code == 200 and saved.json()["open_vault_requests"] is False
    assert client.put("/api/settings", json={"model": "m"}).json()["open_vault_requests"] is False
    assert client.put("/api/settings", json={"open_vault_requests": True}).json()["open_vault_requests"]


def test_legacy_vault_save_preserves_other_named_approvals(client, envelope):
    client.put("/api/vault", json={"envelope": envelope})
    personal = client.get("/api/vaults/default").json()
    work = client.post("/api/vaults", json={"name": "Work", "envelope": envelope}).json()
    principal, _ = agent(client)
    vault = client.app.state.service.vault
    rid = vault.request(principal, "Verify", fields=["number"], vault_name="Work")["request_id"]
    vault.decide(
        rid,
        True,
        vault.epoch,
        payload={"fields": {"number": "work number"}},
        vault_id=work["id"],
        vault_epoch=work["vault_epoch"],
    )
    saved = client.put(
        "/api/vaults/default", json={"envelope": envelope, "expected_revision": personal["revision"]}
    )
    assert saved.status_code == 200, saved.text
    assert client.get("/api/vaults/default").json()["name"] == "Personal"
    assert vault.collect(principal, rid)["payload"]["fields"]["number"] == "work number"


def test_mcp_document_import_crosses_old_transport_cap(client):
    token = client.post("/api/clients", json={"label": "Importer", "writable": True}).json()["token"]
    response = client.post(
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
            "params": {
                "name": "request_vault_import",
                "arguments": {
                    "purpose": "Store larger scan",
                    "filename": "scan.pdf",
                    "data_base64": encoded(5 * 1024 * 1024),
                    "fields": {},
                },
            },
        },
    )
    assert response.status_code == 200, response.text[:200]
    result = response.json()["result"]
    assert not result.get("isError"), result
    info = client.get("/api/vault/requests/" + result["structuredContent"]["request_id"]).json()
    assert info["import_preview"]["size"] == 5 * 1024 * 1024
    client.post("/api/vault/requests/" + info["id"], json={"allow": False, "epoch": info["epoch"]})
    assert "import_payload" not in client.app.state.service.vault.requests[info["id"]]
