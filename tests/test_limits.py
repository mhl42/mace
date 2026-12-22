"""Bounds on what a request may make the service read or compute."""

import json
import time

import pytest

from mace.errors import MaceError
from mace.store import MAX_QUERY

MCP = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-11-25"}


def test_pairing_request_is_bounded_before_authentication(client):
    """Every local process can post to /api/pair. The general limit of 257 MiB applied to it."""
    client.cookies.clear()
    body = b'{"code":"' + b"A" * (100 * 1024) + b'"}'
    answer = client.post("/api/pair", content=body, headers={"Content-Type": "application/json"})
    assert answer.status_code == 413, answer.text
    assert client.post("/api/pair", json={"code": "wrong"}).status_code == 401


def test_context_refuses_a_query_above_its_budget_before_any_work(store, project, markdown, monkeypatch):
    """A read-only client sent a query of 24 MiB and held the project lock for 100 seconds."""
    store.write_page(project, "concepts/launch", markdown, None, create=True)
    monkeypatch.setattr(store, "search", lambda *a, **k: pytest.fail("searched for an oversized query"))
    monkeypatch.setattr(store, "read_page", lambda *a, **k: pytest.fail("read a page for an oversized query"))
    for query, budget in (("staging " * 100, 512), ("x" * (8 * 1024 * 1024), 32000)):
        with pytest.raises(MaceError) as error:
            store.context(project, query, budget)
        assert error.value.code == "LIMIT_EXCEEDED"


def test_search_query_is_bounded(store, project, markdown):
    store.write_page(project, "concepts/launch", markdown, None, create=True)
    with pytest.raises(MaceError) as error:
        store.search(project, "staging " + "x" * MAX_QUERY)
    assert error.value.code == "LIMIT_EXCEEDED"
    longest = "staging " + "x" * (MAX_QUERY - 8)
    assert store.search(project, longest)["items"][0]["concept_id"] == "concepts/launch"
    # A query that fits the largest budget still gets an answer.
    context = store.context(project, "staging " + "x" * 30000, 32000)
    assert context["passages"][0]["concept_id"] == "concepts/launch"


def test_read_only_connection_cannot_send_a_large_mcp_request(client):
    project = client.post("/api/projects", json={"name": "Limits"}).json()["id"]
    reader = client.post("/api/clients", json={"label": "Reader"}).json()["token"]
    writer = client.post("/api/clients", json={"label": "Writer", "writable": True}).json()["token"]

    def call(token, name, arguments):
        return client.post(
            "/mcp",
            headers={**MCP, "Authorization": "Bearer " + token, "Mcp-Method": "tools/call"},
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            },
        )

    large = "x" * (2 * 1024 * 1024)
    refused = call(reader, "search", {"project_id": project, "query": large})
    assert refused.status_code == 413, refused.text
    small = call(reader, "search", {"project_id": project, "query": "staging"})
    assert small.status_code == 200 and not small.json()["result"].get("isError"), small.text
    queued = call(
        writer,
        "ingest_text",
        {"project_id": project, "title": "Large note", "text": large, "idempotency_key": "large"},
    )
    assert queued.status_code == 200 and not queued.json()["result"].get("isError"), queued.text


def test_context_ranks_sections_with_the_words_of_the_search(store, project):
    """The ranking counted every word of the query in every section. A query of 16,000 short
    words within the largest budget held the project lock for 16 seconds on 200 pages."""
    sections = "## A\n\n" + "alpha " * 660 + "\n\n## B\n\n" + "omega " * 660 + "\n"
    store.write_page(
        project, "concepts/two", "---\ntype: Concept\ntitle: Two\n---\n\n" + sections, None, create=True
    )
    # A word counts once, however often the query repeats it: both sections match one word of
    # the query equally often, and the first one in the page is returned.
    context = store.context(project, "alpha " + "omega " * 400, 8000)
    assert context["truncated"] and len(context["passages"]) == 1
    assert context["passages"][0]["markdown"].startswith("## A")
    # Words after the first 30 different ones are not counted.
    late = store.context(project, " ".join(f"filler{n}" for n in range(29)) + " alpha" + " omega" * 400, 8000)
    assert late["passages"][0]["markdown"].startswith("## A")


def test_context_with_many_query_words_does_not_hold_the_lock_for_long(store, project):
    changes = {}
    for page in range(200):
        body = "".join(
            f"## Section {s} of page {page}\n\n"
            + " ".join(f"staging w{(s * 7 + i) % 997}" for i in range(60))
            + "\n\n"
            for s in range(12)
        )
        changes[f"wiki/concepts/p{page}.md"] = (
            f"---\ntype: Concept\ntitle: Page {page}\n---\n\n{body}".encode()
        )
    store._transaction(project, changes, "human:owner", "Build")
    query = ("staging " + "a b c d e f g h i j k l m n o p q r s t u v w x y z " * 700)[:31800]
    started = time.perf_counter()
    context = store.context(project, query, 32000)
    assert time.perf_counter() - started < 15  # Slow CI runners take several times longer than a laptop.
    assert context["truncated"] and context["passages"] == []


def test_search_time_does_not_grow_with_the_square_of_the_matches(store, project):
    """The snippet function of FTS5 took 2 seconds for one page in which the words of the
    query occur 21,600 times, and search asked for a snippet of each result. A read-only
    client reached that with one word repeated 30 times in a query of 240 bytes."""
    common = [f"c{n}" for n in range(30)]
    changes = {}
    for page in range(8):  # One word 720 times in each page.
        body = " ".join(f"staging filler{i % 7}" for i in range(720))
        changes[f"wiki/concepts/one{page}.md"] = (
            f"---\ntype: Concept\ntitle: One {page}\n---\n\n{body}\n".encode()
        )
    for page in range(6):  # Thirty words 720 times each.
        body = " ".join(common[i % 30] for i in range(720 * 30))
        changes[f"wiki/concepts/many{page}.md"] = (
            f"---\ntype: Concept\ntitle: Many {page}\n---\n\n{body}\n".encode()
        )
    store._transaction(project, changes, "human:owner", "Build")
    for query, expected in (("staging " * 30, 8), (" ".join(common), 6)):
        started = time.perf_counter()
        found = store.search(project, query, 20)["items"]
        assert time.perf_counter() - started < 15  # Slow CI runners take several times longer than a laptop.
        assert len(found) == expected and all(item["excerpt"] for item in found)
    started = time.perf_counter()
    store.context(project, "staging " * 30, 8000)
    assert time.perf_counter() - started < 15  # Slow CI runners take several times longer than a laptop.


def test_search_excerpt_shows_the_first_match(store, project):
    filler = " ".join(f"word{n}" for n in range(300))
    body = f"{filler} The staging   checks\nrun before release. {filler}"
    store.write_page(
        project, "concepts/a", f"---\ntype: Concept\ntitle: A\n---\n\n{body}\n", None, create=True
    )
    excerpt = store.search(project, "STAGING staging Staging release")["items"][0]["excerpt"]
    assert "The staging checks run before release." in excerpt
    assert excerpt.startswith(chr(0x2026)) and excerpt.endswith(chr(0x2026)) and len(excerpt.split()) <= 42
    # A word that the index matches in another spelling: the excerpt is the start of the page.
    accent = store.search(project, "st" + chr(0xE4) + "ging")["items"][0]["excerpt"]
    assert accent.startswith("word0 word1") and accent.endswith(chr(0x2026))


def chunks(body, size=65536):
    """A body that the client sends without Content-Length."""
    for offset in range(0, len(body), size):
        yield body[offset : offset + size]


def test_body_without_content_length_gets_the_same_refusal(client):
    """The declared size is tested first. A chunked body has none and is counted while it is
    read. The application must not answer in its own way, or with a server error."""
    reader = client.post("/api/clients", json={"label": "Reader"}).json()["token"]
    project = client.post("/api/projects", json={"name": "Limits"}).json()["id"]
    json_type = {"Content-Type": "application/json"}
    pairing = client.post(
        "/api/pair", content=chunks(b'{"code":"' + b"A" * (100 * 1024) + b'"}'), headers=json_type
    )
    assert pairing.status_code == 413, pairing.text
    assert pairing.json()["error"]["code"] == "LIMIT_EXCEEDED"
    call = {"name": "search", "arguments": {"project_id": project, "query": "x" * (2 * 1024 * 1024)}}
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": call}).encode()
    headers = {**MCP, **json_type, "Authorization": "Bearer " + reader, "Mcp-Method": "tools/call"}
    large = client.post("/mcp", content=chunks(body), headers=headers)
    assert large.status_code == 413, large.text
    assert large.json()["error"]["code"] == "LIMIT_EXCEEDED"
    # A small chunked request still works.
    call["arguments"]["query"] = "staging"
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": call}).encode()
    small = client.post("/mcp", content=chunks(body), headers=headers)
    assert small.status_code == 200 and not small.json()["result"].get("isError"), small.text


def test_search_excerpt_finds_the_match_after_text_that_lowercases_longer(store, project):
    """lower() turns U+0130 into two characters, so an index into the lowered text drifts."""
    body = "\u0130" * 300 + " filler " * 20 + "The needle sits here."
    store.write_page(
        project, "concepts/dotted", f"---\ntype: Concept\ntitle: Dotted\n---\n\n{body}\n", None, create=True
    )
    excerpt = store.search(project, "needle")["items"][0]["excerpt"]
    assert "needle sits here." in excerpt
