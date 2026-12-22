"""Out-of-range numbers and strange digits are refused cleanly, never answered with an internal error.

SQLite holds integers from -2**63 to 2**63 - 1, and int() reads at most 4,300 digits. A value past
either limit used to reach them and fail unexpectedly."""

import json

import pytest
from test_agent_security import page
from test_mcp_contract import Agent

from mace.auth import OWNER

NUMBERS = (2**63, -(2**63) - 1, 10**30)
TEXTS = ("9" * 5000, "\N{SUPERSCRIPT TWO}", str(2**63), "-" + str(2**63 + 1), "9" * 5000 + "-")


def filler(schema):
    kind = schema.get("type")
    if isinstance(kind, list):
        kind = next((k for k in kind if k != "null"), "string")
    return {"integer": 1, "number": 1, "boolean": False, "array": [], "object": {}}.get(kind, "x")


@pytest.fixture
def world(client):
    project = client.post("/api/projects", json={"name": "Extremes"}).json()["id"]
    service = client.app.state.service
    service.call("create_page", OWNER, project_id=project, concept_id="concepts/one", markdown=page("One"))
    return client, project


def test_no_tool_answers_an_extreme_value_with_an_internal_error(world):
    client, project = world
    agent = Agent(client, writable=True)
    tools = agent.rpc("tools/list")["result"]["tools"]
    failures = []
    for tool in tools:
        schema = tool["inputSchema"]
        properties = schema.get("properties", {})
        base = {name: filler(properties[name]) for name in schema.get("required", [])}
        base.update(project_id=project) if "project_id" in properties else None
        for name in ("concept_id", "page"):
            if name in properties:
                base[name] = "concepts/one"
        for name, prop in properties.items():
            if name == "project_id":
                continue
            values = NUMBERS if filler(prop) == 1 else TEXTS if filler(prop) == "x" else ()
            for value in values:
                result = agent.call(tool["name"], **{**base, name: value})
                text = json.dumps(result)
                if "INTERNAL_ERROR" in text or "failed unexpectedly" in text:
                    failures.append((tool["name"], name, str(value)[:12]))
    assert not failures, failures


@pytest.mark.parametrize("value", [str(n) for n in NUMBERS] + list(TEXTS))
def test_no_owner_listing_answers_an_extreme_value_with_http_500(world, value):
    client, project = world
    url = f"/api/projects/{project}"
    requests = [
        ("get", "/api/audit", {"cursor": value}),
        ("get", "/api/projects", {"cursor": value}),
        ("get", url + "/pages", {"cursor": value}),
        ("get", url + "/sources", {"cursor": value}),
        ("get", url + "/jobs", {"cursor": value}),
        ("get", url + "/search", {"query": "one", "cursor": value}),
        ("get", url + "/history", {"concept_id": "concepts/one", "cursor": value}),
        ("get", url + "/history/" + value, {"concept_id": "concepts/one"}),
    ]
    for method, path, params in requests:
        response = getattr(client, method)(path, params=params)
        assert response.status_code < 500, (path, value[:12], response.text[:200])
    restored = (
        client.post(url + "/restore", json={"concept_id": "concepts/one", "seq": int(value)})
        if (value.lstrip("-").isascii() and value.lstrip("-").isdigit() and len(value) < 4000)
        else None
    )
    assert restored is None or restored.status_code < 500, restored.text[:200]
