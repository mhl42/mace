"""The sources an agent adds to a page: which resources count as an http(s) URL, and what the check costs."""

import json

import pytest
from test_links import completes
from test_scopes import agent, refused

# http:// or https:// in lower case, one character that is neither whitespace nor a slash, then
# anything without whitespace. Both lists hold the answers of the pattern the check used first.
URLS = [
    "http://a",
    "https://example.com",
    "https://example.com/",
    "https://example.com/a/b.md?c=d&e=f#g",
    "https://example.com//a",
    "http://[2001:db8::1]:8080/x",
    "https://user:secret@example.com:8443/report%202025.pdf",
    "https://b\u00fccher.example/stra\u00dfe",
    "http://?",
    "http://:80",
    "https://a\u200bb",  # A zero width space is not whitespace.
]
NOT_URLS = [
    "http://",
    "https://",
    "http:///",
    "https:///example.com",
    "http:// example.com",
    "https://example.com/a b",
    "https://example.com ",
    "https://example.com\n",
    "https://example.com\r\n",
    "\nhttps://example.com",
    " https://example.com",
    "https://example.com/a\tb",
    "https://example.com/a\u00a0b",
    "https://example.com/a\u2028b",
    "https://\u3000example.com",
    "HTTP://example.com",
    "Https://example.com",
    "http:/example.com",
    "http:example.com",
    "httpss://example.com",
    "ftp://example.com",
    "//example.com",
    "example.com",
    "see https://example.com",
]


@pytest.fixture
def proposer(client):
    """An agent that may only propose page changes, and a project."""
    project = client.post("/api/projects", json={"name": "Sources"}).json()["id"]
    _, principal = agent(client, capabilities=["pages"])
    return client.app.state.service, project, principal


def cited(resource):
    # A JSON string is a YAML double-quoted scalar: the page holds exactly this resource.
    return f"---\ntype: Concept\ntitle: Cited\nsources:\n- resource: {json.dumps(resource)}\n---\n\nBody.\n"


@pytest.mark.parametrize("resource", URLS)
def test_an_agent_may_cite_an_http_url(proposer, resource):
    service, project, principal = proposer
    job = service.call(
        "create_page",
        principal,
        project_id=project,
        concept_id="concepts/cited",
        markdown=cited(resource),
        idempotency_key="a",
    )
    assert job["state"] == "needs_review"


@pytest.mark.parametrize("resource", NOT_URLS)
def test_a_resource_that_is_not_an_http_url_is_refused(proposer, resource):
    service, project, principal = proposer
    error = refused(
        service,
        principal,
        "create_page",
        project_id=project,
        concept_id="concepts/cited",
        markdown=cited(resource),
        idempotency_key="a",
    )["error"]
    assert error["code"] == "VALIDATION_ERROR" and "nor an http(s) URL" in error["message"]


def test_the_url_check_is_linear(tmp_path):
    """The check runs before anything is stored, for an agent that may only propose page changes."""
    code = """
import sys
from mace.auth import Principal
from mace.errors import MaceError
from mace.jobs import Jobs
from mace.service import Service
from mace.store import Store

store = Store(__import__("pathlib").Path(sys.argv[1]))
project = store.create_project("Research")["id"]
resource = "http://" + "a" * int(sys.argv[2]) + " b"
try:
    Service(store, Jobs(store, None)).call(
        "create_page",
        Principal("abc123", "agent:abc123", True),
        project_id=project,
        concept_id="concepts/cited",
        markdown=f'---\\ntype: Concept\\ntitle: T\\nsources:\\n  - resource: "{resource}"\\n---\\n\\nBody.\\n',
        idempotency_key="k",
    )
except MaceError as error:
    assert error.code == "VALIDATION_ERROR", error.code
else:
    raise AssertionError("The resource holds a space: it is not a URL.")
store.close()
"""
    assert completes(code, 30, str(tmp_path / "data"), str(512 * 1024))
