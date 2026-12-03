import sqlite3
import uuid

import pytest

from mace.auth import MAX_SCOPE_PROJECTS, OWNER
from mace.errors import MaceError
from mace.store import Store

CITED = "---\ntype: Concept\ntitle: Note\nsources:\n- resource: https://example.com/evidence\n---\n\nBody.\n"


def projects(client):
    names = ("Client A", "Client B")
    return [client.post("/api/projects", json={"name": name}).json()["id"] for name in names]


def agent(client, **settings):
    created = client.post("/api/clients", json={"label": "Scoped", **settings})
    assert created.status_code == 200, created.text
    return created.json(), client.app.state.credentials.client(created.json()["token"])


def refused(service, principal, name, **arguments):
    with pytest.raises(MaceError) as error:
        service.call(name, principal, **arguments)
    return error.value.result()


def test_a_scoped_client_cannot_reach_or_detect_other_projects(client, markdown):
    service = client.app.state.service
    allowed, other = projects(client)
    for project in (allowed, other):
        service.call("create_page", OWNER, project_id=project, concept_id="concepts/note", markdown=markdown)
    job = service.call(
        "ingest_text", OWNER, project_id=other, title="Note", text="Text", idempotency_key=None
    )
    created, principal = agent(client, writable=True, projects=[allowed])
    assert created["projects"] == [allowed]
    assert [p["id"] for p in service.call("list_projects", principal)["items"]] == [allowed]
    assert service.call("read_page", principal, project_id=allowed, concept_id="concepts/note")["title"]
    assert service.call("search", principal, project_id=allowed, query="staging")["items"]
    missing = str(uuid.uuid4())
    operations = {
        "get_project": {},
        "list_pages": {},
        "read_page": {"concept_id": "concepts/note"},
        "search": {"query": "staging"},
        "get_context": {"query": "staging"},
        "list_sources": {},
        "read_source": {"source_id": "unknown"},
        "get_job": {"job_id": job["id"]},
        "cancel_job": {"job_id": job["id"]},
        "ingest_url": {"url": "https://example.com/", "idempotency_key": "a"},
        "ingest_text": {"title": "Note", "text": "Text", "idempotency_key": "b"},
        "create_page": {"concept_id": "concepts/new", "markdown": CITED, "idempotency_key": "c"},
        "update_page": {"concept_id": "concepts/note", "markdown": CITED, "expected_revision": "x"},
    }
    for name, arguments in operations.items():
        hidden = refused(service, principal, name, project_id=other, **arguments)
        assert hidden["error"]["code"] == "PROJECT_NOT_FOUND", name
        # An existing project outside the scope and an unknown ID give the same answer.
        assert hidden == refused(service, principal, name, project_id=missing, **arguments), name
    assert "concepts/new" not in {
        p["concept_id"] for p in service.call("list_pages", OWNER, project_id=other)["items"]
    }
    # A read-only scoped client gets the same answer for a write: no capability error to compare.
    _, reader = agent(client, projects=[allowed])
    for target in (other, missing):
        hidden = refused(
            service, reader, "create_page", project_id=target, concept_id="concepts/x", markdown=CITED
        )
        assert hidden["error"]["code"] == "PROJECT_NOT_FOUND"
    assert (
        refused(service, reader, "create_page", project_id=allowed, concept_id="concepts/x", markdown=CITED)[
            "error"
        ]["code"]
        == "FORBIDDEN"
    )


def test_owner_changes_a_scope_and_the_next_request_uses_it(client):
    service, credentials = client.app.state.service, client.app.state.credentials
    first, second = projects(client)
    created, _ = agent(client)
    assert created["projects"] is None

    def visible():
        principal = credentials.client(created["token"])
        return {p["id"] for p in service.call("list_projects", principal)["items"]}

    assert visible() == {first, second}
    path = "/api/clients/" + created["id"]
    assert client.patch(path, json={"projects": [second, second]}).json() == {
        "id": created["id"],
        "projects": [second],
    }
    assert visible() == {second}
    listed = {c["id"]: c for c in client.get("/api/clients").json()["items"]}
    assert listed[created["id"]]["projects"] == [second]
    # A project made later is outside a selected scope and inside an unrestricted one.
    third = client.post("/api/projects", json={"name": "Client C"}).json()["id"]
    assert visible() == {second}
    assert client.patch(path, json={"projects": None}).json()["projects"] is None
    assert visible() == {first, second, third}
    for bad, status in (
        ([], 400),
        ([str(uuid.uuid4())], 404),
        (["../" + first], 404),
        ([first] * (MAX_SCOPE_PROJECTS + 1), 422),
    ):
        assert client.patch(path, json={"projects": bad}).status_code == status, bad
        assert client.post("/api/clients", json={"label": "Bad", "projects": bad}).status_code == status
    assert client.patch(path, json={}).status_code == 422
    assert visible() == {first, second, third}
    client.delete(path)
    assert client.patch(path, json={"projects": [first]}).status_code == 404
    assert client.patch("/api/clients/unknown", json={"projects": None}).status_code == 404


def test_connections_from_before_scopes_keep_all_projects(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    db = sqlite3.connect(data / "state.sqlite")
    db.execute(
        """CREATE TABLE clients (id TEXT PRIMARY KEY, label TEXT, hash TEXT UNIQUE,
        writable INTEGER, revoked INTEGER DEFAULT 0, created TEXT)"""
    )
    db.execute("INSERT INTO clients VALUES ('old','Old agent','hash',1,0,'2026-01-01T00:00:00Z')")
    db.commit()
    db.close()
    store = Store(data)
    try:
        with store.sql() as connection:
            row = connection.execute("SELECT * FROM clients").fetchone()
        assert row["label"] == "Old agent" and row["projects"] is None
    finally:
        store.close()
    Store(data).close()  # The migration runs once.
