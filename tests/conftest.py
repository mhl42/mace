import pytest
from fastapi.testclient import TestClient

from mace import extract
from mace.api import create_app
from mace.store import Store


@pytest.fixture(autouse=True)
def converter_private_paths(monkeypatch):
    # A service has one data directory. Without this, each test's store stays private for
    # all later tests, and a test tool beside those stores becomes unreadable to converters.
    monkeypatch.setattr(extract, "PRIVATE_PATHS", set())


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "data")
    yield s
    s.close()


@pytest.fixture
def project(store):
    return store.create_project("Research", "A source-backed project")["id"]


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "app", start_workers=False)
    with TestClient(app, base_url="http://127.0.0.1:7820") as c:
        c.headers["Origin"] = "http://127.0.0.1:7820"
        paired = c.post("/api/pair", json={"code": app.state.credentials.pairing_code})
        assert paired.status_code == 200, paired.text
        c.headers["X-Mace-CSRF"] = paired.json()["csrf"]
        yield c


@pytest.fixture
def markdown():
    return "---\ntype: Concept\ntitle: Launch checklist\ntags: [release]\ncustom_field: preserved\n---\n\n# Launch checklist\n\nRun the staging checks before release.\n"
