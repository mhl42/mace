"""Agents send a file from their computer: a one-time link from create_upload, then an HTTP PUT."""

from contextlib import nullcontext
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient
from test_agent_security import connect, refused, setup  # noqa: F401

from mace import api
from mace import service as service_module
from mace.auth import OWNER, request_origin


def link(service, principal, project, filename="notes.md"):
    made = service.call("create_upload", principal, project_id=project, filename=filename)
    return made, urlsplit(made["upload_url"]).path


def stranger(client):
    """A client with no browser session or token: the link alone must be enough. Not started as a
    context manager, so the app's lifespan, already running for the owner's client, is not run again."""
    return nullcontext(TestClient(client.app, base_url="http://127.0.0.1:7820"))


def test_an_agent_uploads_a_file_once_through_its_link(setup):  # noqa: F811
    client, service, project = setup
    _, agent = connect(client, "Laptop", capabilities=["ingest"])
    made, path = link(service, agent, project, "~/Documents/Q3 notes.md")
    assert made["filename"] == "Q3 notes.md" and made["method"] == "PUT"
    assert made["upload_url"].startswith("http://127.0.0.1:7820/upload/")
    assert made["upload_url"] in made["command"]
    with stranger(client) as other:
        empty = other.put(path, content=b"")
        assert empty.status_code == 400, empty.text
        # An empty body leaves the link unused.
        sent = other.put(path, content=b"# Q3\n\nRevenue grew.\n")
        assert sent.status_code == 200, sent.text
        job = sent.json()
        assert job["state"] == "queued" and job["job_id"] and job["title"] == "Q3 notes.md"
        again = other.put(path, content=b"# Q3\n")
        assert again.status_code == 404 and again.json()["error"]["code"] == "UPLOAD_NOT_FOUND"
        unknown = other.put("/upload/not-a-real-link", content=b"x")
        assert unknown.status_code == 404
    jobs = client.get(f"/api/projects/{project}/jobs").json()["items"]
    queued = next(j for j in jobs if j["title"] == "Q3 notes.md")
    assert queued["actor"] == agent.label


def test_links_follow_the_connection_as_it_is_when_the_file_arrives(setup):  # noqa: F811
    client, service, project = setup
    created, agent = connect(client, "Laptop", capabilities=["ingest"])
    assert (
        refused(
            service,
            connect(client, "Reader", capabilities=[])[1],
            "create_upload",
            project_id=project,
            filename="a.md",
        ).code
        == "FORBIDDEN"
    )
    other_project = client.post("/api/projects", json={"name": "Other"}).json()["id"]
    _, scoped = connect(client, "Scoped", capabilities=["ingest"], projects=[project])
    assert (
        refused(service, scoped, "create_upload", project_id=other_project, filename="a.md").code
        == "PROJECT_NOT_FOUND"
    )

    _, lost = link(service, agent, project)
    _, revoked = link(service, agent, project)
    client.patch("/api/clients/" + created["id"], json={"capabilities": []})
    with stranger(client) as other:
        assert other.put(lost, content=b"text").status_code == 403
        assert client.delete("/api/clients/" + created["id"]).status_code == 200
        assert other.put(revoked, content=b"text").status_code == 401


def test_links_expire_are_limited_and_check_the_name(setup, monkeypatch):  # noqa: F811
    client, service, project = setup
    _, agent = connect(client, "Laptop", capabilities=["ingest"])
    for bad in ("", "../", "a\x00b.pdf", "x" * 241):
        assert refused(service, agent, "create_upload", project_id=project, filename=bad).code in (
            "VALIDATION_ERROR",
        )
    _, path = link(service, agent, project)
    clock = service_module.time.time
    monkeypatch.setattr(service_module.time, "time", lambda: clock() + service_module.UPLOAD_SECONDS + 1)
    with stranger(client) as other:
        assert other.put(path, content=b"late").status_code == 404
    monkeypatch.setattr(service_module.time, "time", clock)

    monkeypatch.setattr(service_module, "UPLOADS_PER_CLIENT", 2)
    link(service, agent, project)
    link(service, agent, project)
    assert refused(service, agent, "create_upload", project_id=project, filename="a.md").code == (
        "LIMIT_EXCEEDED"
    )
    # Another connection has its own allowance; the owner may make links too.
    _, second = connect(client, "Desktop", capabilities=["ingest"])
    link(service, second, project)
    link(service, OWNER, project)


def test_a_file_over_the_limit_is_refused_before_it_is_read(setup, monkeypatch):  # noqa: F811
    client, service, project = setup
    _, agent = connect(client, "Laptop", capabilities=["ingest"])
    _, path = link(service, agent, project)
    monkeypatch.setattr(api, "MAX_INPUT", 10)
    with stranger(client) as other:
        too_big = other.put(path, content=b"x" * 11)
        assert too_big.status_code == 413
        monkeypatch.setattr(api, "MAX_INPUT", 1024)
        # A refused body leaves the link unused.
        assert other.put(path, content=b"small").status_code == 200


def test_a_link_is_checked_before_the_file_is_read(setup):  # noqa: F811
    client, service, project = setup
    _, agent = connect(client, "Laptop", capabilities=["ingest"])
    _, path = link(service, agent, project)
    read = []

    def body():
        read.append(True)
        yield b"# Notes\n"

    with stranger(client) as other:
        # Anyone may send to /upload/: without a good link, none of the declared body is read.
        unknown = other.put(
            "/upload/" + "x" * 43, content=body(), headers={"Content-Length": str(api.MAX_INPUT)}
        )
        assert unknown.status_code == 404 and unknown.json()["error"]["code"] == "UPLOAD_NOT_FOUND"
        assert not read
        assert other.put(path, content=body()).status_code == 200
        assert read


def test_a_second_upload_while_the_first_is_read_does_not_queue_the_file_twice(setup):  # noqa: F811
    client, service, project = setup
    _, agent = connect(client, "Laptop", capabilities=["ingest"])
    _, path = link(service, agent, project)
    answers = []
    with stranger(client) as other:

        def body():
            # The second upload finds the link being read, and is refused before its file is read.
            answers.append(other.put(path, content=b"# Second\n"))
            yield b"# First\n"

        answers.append(other.put(path, content=body()))
    assert [a.status_code for a in answers] == [404, 200]
    assert answers[0].json()["error"]["code"] == "UPLOAD_NOT_FOUND"
    titles = [j["title"] for j in client.get(f"/api/projects/{project}/jobs").json()["items"]]
    assert titles.count("notes.md") == 1


def test_the_link_uses_the_address_the_agent_connected_to(setup):  # noqa: F811
    client, service, project = setup
    _, agent = connect(client, "Remote", capabilities=["ingest"])
    token = request_origin.set("https://mace.example.net")
    try:
        made, _ = link(service, agent, project, "report.pdf")
    finally:
        request_origin.reset(token)
    assert made["upload_url"].startswith("https://mace.example.net/upload/")


@pytest.mark.parametrize("method", ["put", "post"])
def test_upload_accepts_put_and_post(setup, method):  # noqa: F811
    client, service, project = setup
    _, agent = connect(client, "Laptop", capabilities=["ingest"])
    _, path = link(service, agent, project)
    with stranger(client) as other:
        assert getattr(other, method)(path, content=b"text").status_code == 200


def test_a_link_is_read_by_one_request_at_a_time_and_a_revoked_one_not_at_all(setup):  # noqa: F811
    client, service, project = setup
    created, agent = connect(client, "Laptop", capabilities=["ingest"])
    _, path = link(service, agent, project)
    read = []

    def body(name):
        read.append(name)
        yield b"# Notes\n"

    with stranger(client) as other:
        answers = []

        def first():
            # While the first file is read, a second request for the same link reads nothing.
            answers.append(other.put(path, content=body("second")))
            read.append("first")
            yield b"# First\n"

        answers.append(other.put(path, content=first()))
        assert [a.status_code for a in answers] == [404, 200] and read == ["first"]

        # A request whose file did not arrive leaves the link usable.
        _, again = link(service, agent, project)
        assert other.put(again, content=b"").status_code == 400
        assert other.put(again, content=b"# Later\n").status_code == 200

        # A link of a connection revoked since is refused before its file is read.
        _, revoked = link(service, agent, project)
        assert client.delete("/api/clients/" + created["id"]).status_code == 200
        read.clear()
        refused_upload = other.put(revoked, content=body("revoked"))
        assert refused_upload.status_code == 401 and not read
