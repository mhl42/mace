"""Contradictions between connected projects: detection, precedence, resolution and visibility."""

import pytest
from test_scopes import agent
from workspace_fakes import WorkspaceProvider

from mace.auth import OWNER
from mace.workspace import Workspace, precedence


def page(title, *lines):
    return (
        f"---\ntype: Concept\ntitle: {title}\nsources:\n- resource: https://example.com/vat\n---\n\n# {title}\n\n"
        + "\n\n".join(lines)
        + "\n"
    )


@pytest.mark.parametrize(
    ("a", "b", "scoped", "expected"),
    [
        ({"source_date": "2024-01"}, {"source_date": "2025-06-01"}, False, "update_a"),
        ({"source_date": "2026"}, {"source_date": "2025-12-31", "primary": True}, False, "update_b"),
        ({"primary": True}, {}, False, "update_b"),
        ({"source_date": "2024", "primary": True}, {"source_date": "2024"}, False, "update_b"),
        ({}, {}, False, "owner"),
        ({"source_date": "2024"}, {"source_date": "2025"}, True, "scoped"),
    ],
)
def test_precedence(a, b, scoped, expected):
    suggestion, rule = precedence(a, b, scoped)
    assert suggestion == expected and rule


@pytest.fixture
async def topic(client):
    service = client.app.state.service
    ids = {n: client.post("/api/projects", json={"name": n}).json()["id"] for n in ("North", "South")}
    _, writer = agent(client, writable=True, direct_publish=True)
    service.call(
        "create_page",
        writer,
        project_id=ids["North"],
        concept_id="concepts/vat",
        markdown=page("VAT", "The VAT rate applies to invoices.", "Rate: 20%", "Date: 2024-01-01"),
    )
    service.call(
        "create_page",
        OWNER,
        project_id=ids["South"],
        concept_id="concepts/vat",
        markdown=page("VAT", "The VAT rate changed this year.", "Rate: 22%", "Date: 2025-06-01"),
    )
    for p in ids.values():
        client.patch(f"/api/projects/{p}", json={"connected": True})
    provider = WorkspaceProvider()
    workspace = Workspace(client.app.state.store, provider=provider)
    service.workspace = workspace
    await workspace.run(workspace.start()["id"])
    workspace.decide(workspace.connections(OWNER, "proposed")[0]["id"], True)
    return ids, workspace, provider


async def test_a_second_run_finds_the_conflict_and_suggests_the_newer_source(client, topic):
    ids, workspace, provider = topic
    assert workspace.estimate()["topics"] == 1
    run = await workspace.run(workspace.start()["id"])
    assert run["stats"]["conflicts"] == 1 and provider.calls[-1] == "ConflictReport"
    [conflict] = client.get("/api/workspace/conflicts", params={"status": "open"}).json()["items"]
    north = "a" if conflict["a"]["project_id"] == ids["North"] else "b"
    assert conflict[north]["claim"] == "Rate: 20%" and conflict[north]["source_date"] == "2024-01-01"
    # The North page relies on the older source: MACE suggests updating it, and decides nothing.
    assert conflict["suggestion"] == "update_" + north and "newer dated source" in conflict["rule"]
    # Unchanged pages are not compared again.
    calls = len(provider.calls)
    await workspace.run(workspace.start()["id"])
    assert len(provider.calls) == calls
    graph = client.get("/api/workspace/graph").json()
    assert [e["kind"] for e in graph["edges"] if e["kind"] == "conflict"] == ["conflict"]
    panel = client.get(
        f"/api/projects/{ids['North']}/connections", params={"concept_id": "concepts/vat"}
    ).json()
    assert [k["status"] for k in panel["conflicts"]] == ["open"]


async def test_picking_the_right_side_proposes_a_correction_that_closes_the_conflict(client, topic):
    ids, workspace, provider = topic
    await workspace.run(workspace.start()["id"])
    [conflict] = workspace.conflicts(OWNER, "open")
    assert conflict["summary"]
    north = "a" if conflict["a"]["project_id"] == ids["North"] else "b"
    # The fixture's workspace holds the test model; the HTTP route's workspace has none configured.
    done = await workspace.resolve_conflict(conflict["id"], "update_" + north)
    assert done["status"] == "open" and done["edits"][0]["outcome"] == "proposed"
    assert provider.calls[-1] == "ClaimCorrection"
    store = client.app.state.store
    before = store.read_page(ids["North"], "concepts/vat")["revision"]
    [proposal] = client.get("/api/workspace/proposals", params={"project_id": ids["North"]}).json()["items"]
    # The outdated claim is rewritten from the other side, and cites the page it comes from.
    assert proposal["message"] == "Correct VAT in VAT" and proposal["correction"] == "rewritten"
    assert proposal["title"] == "VAT" and "South" in proposal["reason"]
    assert "Rate: 20%" not in proposal["after"]
    assert f"Rate: 22% (see [VAT](mace://{ids['South']}/concepts/vat) in South)" in proposal["after"]
    assert "Possibly outdated" not in proposal["after"]
    assert store.read_page(ids["North"], "concepts/vat")["revision"] == before  # Nothing changed yet.
    client.post(f"/api/workspace/proposals/{proposal['id']}", json={"accept": True})
    assert "Rate: 22%" in store.read_page(ids["North"], "concepts/vat")["body"]
    assert workspace.conflicts(OWNER, "resolved")[0]["id"] == conflict["id"]
    assert (
        client.post(f"/api/workspace/conflicts/{conflict['id']}", json={"action": "dismiss"}).status_code
        == 409
    )


async def test_without_a_usable_correction_the_page_gets_a_note(client, topic):
    ids, workspace, provider = topic
    await workspace.run(workspace.start()["id"])
    [conflict] = workspace.conflicts(OWNER, "open")
    north = "a" if conflict["a"]["project_id"] == ids["North"] else "b"
    provider.correct = False  # The model quotes a passage the page does not have.
    await workspace.resolve_conflict(conflict["id"], "update_" + north)
    [proposal] = workspace.proposals(ids["North"])
    assert proposal["correction"] == "note" and "possibly outdated" in proposal["message"]
    assert "Rate: 20%" in proposal["after"] and "Possibly outdated" in proposal["after"]
    assert f"mace://{ids['South']}/concepts/vat" in proposal["after"]


async def test_a_scoped_difference_adds_a_note_on_both_pages(client, topic):
    ids, workspace, _ = topic
    await workspace.run(workspace.start()["id"])
    [conflict] = workspace.conflicts(OWNER, "open")
    done = await workspace.resolve_conflict(conflict["id"], "scoped")
    assert done["status"] == "scoped"
    # The agent's page takes the note; the owner's protected page gets a proposal.
    assert {e["project_id"]: e["outcome"] for e in done["edits"]} == {
        ids["North"]: "applied",
        ids["South"]: "proposed",
    }
    store = client.app.state.store
    assert "Scoped difference" in store.read_page(ids["North"], "concepts/vat")["body"]


async def test_a_waiting_scoped_note_does_not_name_the_other_project_to_an_agent(client, topic):
    """Of a note that waits for review, a connection scoped to one project reads the title only."""
    ids, workspace, _ = topic
    await workspace.run(workspace.start()["id"])
    [conflict] = workspace.conflicts(OWNER, "open")
    await workspace.resolve_conflict(conflict["id"], "scoped")
    service = client.app.state.service
    _, alone = agent(client, projects=[ids["South"]])
    reviews = service.call("list_reviews", alone, project_id=ids["South"])
    feed = service.call("recent_changes", alone, project_id=ids["South"])
    title = "Note a scoped difference with a page of another project"
    assert [r["title"] for r in reviews["items"]] == [title]
    assert [w["title"] for w in feed["waiting"]] == [title]
    for seen in (reviews, feed):
        assert "North" not in str(seen) and ids["North"] not in str(seen)
    # The owner reviews the note itself, and the note names the project.
    [proposal] = client.get("/api/workspace/proposals", params={"project_id": ids["South"]}).json()["items"]
    assert proposal["message"] == title and proposal["conflict_id"] == conflict["id"]
    assert "in North gives a different account" in proposal["after"]


async def test_agents_and_context_see_conflicts_only_inside_their_scope(client, topic):
    ids, workspace, _ = topic
    await workspace.run(workspace.start()["id"])
    service = client.app.state.service
    _, both = agent(client, projects=list(ids.values()))
    assert len(service.call("list_conflicts", both)["items"]) == 1
    assert len(service.call("list_conflicts", both, topic="VAT", status="open")["items"]) == 1
    context = service.call("get_context", both, project_id=ids["North"], query="VAT rate", projects="all")
    assert [k["status"] for k in context["conflicts"]] == ["open"]
    assert service.call("get_topic", both, topic="vat")["conflicts"][0]["status"] == "open"
    _, alone = agent(client, projects=[ids["North"]])
    assert service.call("list_conflicts", alone)["items"] == []
    context = service.call("get_context", alone, project_id=ids["North"], query="VAT rate", projects="all")
    assert context["conflicts"] == [] and "South" not in str(context)
    client.patch(f"/api/projects/{ids['South']}", json={"connected": False})
    assert service.call("list_conflicts", both)["items"] == []
