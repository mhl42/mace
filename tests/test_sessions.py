import hashlib
import io
import time
import zipfile

import pytest
from fastapi.testclient import TestClient

from mace.api import create_app
from mace.auth import BROWSER_SESSION_SECONDS

ORIGIN = "http://127.0.0.1:7820"


def test_remembered_browser_restart_and_durable_disconnect(tmp_path):
    data = tmp_path / "remembered"
    app = create_app(data, start_workers=False)
    with TestClient(app, base_url=ORIGIN) as client:
        client.headers["Origin"] = ORIGIN
        paired = client.get("/api/session")
        assert paired.status_code == 200
        token = client.cookies["mace_session"]
        csrf = paired.json()["csrf"]
        assert f"Max-Age={BROWSER_SESSION_SECONDS}" in paired.headers["set-cookie"]
        assert "HttpOnly" in paired.headers["set-cookie"]
        assert "SameSite=strict" in paired.headers["set-cookie"]
        with app.state.store.sql() as db:
            row = db.execute("SELECT * FROM browser_sessions").fetchone()
        assert row["hash"] == hashlib.sha256(token.encode()).hexdigest()
        assert token not in str(tuple(row))

    restarted = create_app(data, start_workers=False)
    with TestClient(restarted, base_url=ORIGIN) as client:
        client.headers["Origin"] = ORIGIN
        assert client.get("/api/session").status_code == 200  # Local browsers open directly.
        client.headers["Cookie"] = "mace_session=" + token
        remembered = client.get("/api/session")
        assert remembered.status_code == 200
        assert remembered.json()["csrf"] == csrf
        assert f"Max-Age={BROWSER_SESSION_SECONDS}" in remembered.headers["set-cookie"]
        assert client.post("/api/projects", json={"name": "CSRF required"}).status_code == 403
        client.headers["X-Mace-CSRF"] = csrf
        project = client.post("/api/projects", json={"name": "Remembered owner"})
        assert project.status_code == 200
        archive = client.get("/api/projects/" + project.json()["id"] + "/export?full=true")
        with zipfile.ZipFile(io.BytesIO(archive.content)) as z:
            assert not any("session" in name or "state.sqlite" in name for name in z.namelist())
        disconnected = client.post("/api/logout")
        assert disconnected.status_code == 200
        assert "Max-Age=0" in disconnected.headers["set-cookie"]
        # Replaying the old cookie still fails even if the browser didn't delete it.
        assert client.get("/api/projects").status_code == 401

    again = create_app(data, start_workers=False)
    with TestClient(again, base_url=ORIGIN) as client:
        client.headers["Cookie"] = "mace_session=" + token
        assert client.get("/api/projects").status_code == 401


def test_browser_session_renews_only_on_workspace_load_and_expires(client):
    store = client.app.state.store
    with store.sql() as db:
        db.execute("UPDATE browser_sessions SET expires=?", (int(time.time()) + 60,))
        before = db.execute("SELECT expires FROM browser_sessions").fetchone()[0]
    assert client.get("/api/projects").status_code == 200
    with store.sql() as db:
        assert db.execute("SELECT expires FROM browser_sessions").fetchone()[0] == before
    response = client.get("/api/session")
    assert response.status_code == 200
    assert f"Max-Age={BROWSER_SESSION_SECONDS}" in response.headers["set-cookie"]
    with store.sql() as db:
        assert db.execute("SELECT expires FROM browser_sessions").fetchone()[0] > time.time() + 364 * 86400
        db.execute("UPDATE browser_sessions SET expires=0")
    assert client.get("/api/projects").status_code == 401
    assert client.get("/api/session").status_code == 200
    with store.sql() as db:
        assert db.execute("SELECT count(*) FROM browser_sessions").fetchone()[0] == 1


def test_forgetting_one_browser_does_not_disconnect_another(client):
    first = client.cookies["mace_session"]
    first_csrf = client.get("/api/session").json()["csrf"]
    client.cookies.clear()
    second_csrf = client.get("/api/session").json()["csrf"]
    second = client.cookies["mace_session"]
    assert first != second
    client.post("/api/logout", headers={"Cookie": "mace_session=" + first, "X-Mace-CSRF": first_csrf})
    assert client.get("/api/projects", headers={"Cookie": "mace_session=" + first}).status_code == 401
    response = client.get("/api/session", headers={"Cookie": "mace_session=" + second})
    assert response.status_code == 200 and response.json()["csrf"] == second_csrf


@pytest.mark.parametrize(
    "headers",
    [
        {"Origin": "https://evil.example"},
        {"Host": "evil.example:7820"},
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "same-site"},
    ],
)
def test_session_bootstrap_rejects_foreign_browser_requests(client, headers):
    client.cookies.clear()
    assert client.get("/api/session", headers=headers).status_code == 403
    assert client.get("/api/projects").status_code == 401
