"""Find connections: candidates without a model, judged pairs, review, topics, and visibility."""

import pytest
from test_scopes import agent, refused
from workspace_fakes import WorkspaceProvider

from mace.auth import OWNER
from mace.workspace import Workspace, add_see_also


def page(title, body, sources=False):
    cited = "sources:\n- resource: https://example.com/evidence\n" if sources else ""
    return f"---\ntype: Concept\ntitle: {title}\n{cited}---\n\n# {title}\n\n{body}\n"


@pytest.fixture
def setup(client):
    service = client.app.state.service
    ids = {n: client.post("/api/projects", json={"name": n}).json()["id"] for n in ("North", "South", "Away")}

    def write(p, cid, md, who=OWNER):
        return service.call("create_page", who, project_id=ids[p], concept_id=cid, markdown=md)

    _, writer = agent(client, writable=True, direct_publish=True)
    write("North", "concepts/acme", page("Acme", "Acme builds rockets. VAT IT12345678901.", True), writer)
    write("North", "concepts/weather", page("Weather", "It rains in spring."))
    write("South", "concepts/acme", page("Acme", "Acme sells rockets abroad. VAT IT 123 456 789 01."))
    write("South", "concepts/tea", page("Tea", "Tea is brewed hot."))
    write("Away", "concepts/acme", page("Acme", "Acme is a cartoon company."))
    for name in ("North", "South"):
        client.patch(f"/api/projects/{ids[name]}", json={"connected": True})
    workspace = Workspace(client.app.state.store, provider=WorkspaceProvider())
    service.workspace = workspace
    return ids, workspace


def test_candidates_come_only_from_connected_projects(setup):
    ids, workspace = setup
    pairs = workspace.candidates()
    assert [(p["a"]["project"], p["b"]["project"], p["a"]["id"]) for p in pairs] == [
        tuple(sorted([ids["North"], ids["South"]])) + ("concepts/acme",)
    ]
    assert "same name" in pairs[0]["reasons"]
    assert any(r.startswith("shared identifier it12345678901") for r in pairs[0]["reasons"])


async def test_find_connections_proposes_then_the_owner_decides(client, setup):
    ids, workspace = setup
    estimate = client.post("/api/workspace/runs", json={}).json()
    assert estimate["pairs"] == 1 and estimate["calls"] == 1
    run = workspace.start()
    done = await workspace.run(run["id"])
    assert done["state"] == "completed" and done["stats"]["proposed"] == 1
    [proposed] = workspace.connections(OWNER, "proposed")
    assert proposed["relation"] == "same_topic" and proposed["topic"] == "Acme"
    north = proposed["a"] if proposed["a"]["project_id"] == ids["North"] else proposed["b"]
    assert north["quote"] == "Acme builds rockets."
    # Judged at these revisions: not a candidate again.
    assert workspace.candidates() == []
    decided = client.post(
        f"/api/workspace/connections/{proposed['id']}", json={"accept": True, "see_also": True}
    ).json()
    assert decided["status"] == "accepted"
    outcomes = {e["project_id"]: e["outcome"] for e in decided["edits"]}
    # The agent's page takes the link at once; the owner's own page gets a proposal to review.
    assert outcomes == {ids["North"]: "applied", ids["South"]: "proposed"}
    store = client.app.state.store
    north_page = store.read_page(ids["North"], "concepts/acme")
    assert f"(mace://{ids['South']}/concepts/acme)" in north_page["body"]
    # A See also list is navigation, not a claim: the page's evidence count is unchanged.
    assert north_page["uncited_blocks"] == 1
    [proposal] = client.get("/api/workspace/proposals", params={"project_id": ids["South"]}).json()["items"]
    client.post(f"/api/workspace/proposals/{proposal['id']}", json={"accept": True})
    south = store.read_page(ids["South"], "concepts/acme")
    assert f"(mace://{ids['North']}/concepts/acme)" in south["body"] and south["protected"]
    topics = client.get("/api/workspace/topics").json()["items"]
    assert [t["topic"] for t in topics] == ["Acme"] and len(topics[0]["projects"]) == 2
    panel = client.get(
        f"/api/projects/{ids['North']}/connections", params={"concept_id": "concepts/acme"}
    ).json()
    assert [c["status"] for c in panel["items"]] == ["accepted"]


async def test_agents_see_connections_only_inside_their_scope(client, setup):
    ids, workspace = setup
    run = workspace.start()
    await workspace.run(run["id"])
    [proposed] = workspace.connections(OWNER, "proposed")
    workspace.decide(proposed["id"], True)
    service = client.app.state.service
    _, both = agent(client, projects=[ids["North"], ids["South"]])
    listed = service.call("list_connections", both, project_id=ids["North"], concept_id="concepts/acme")
    assert [i["page"]["project_name"] for i in listed["items"]] == ["South"]
    topic = service.call("get_topic", both, topic="acme")
    assert {p["project_name"] for p in topic["projects"]} == {"North", "South"}
    _, alone = agent(client, projects=[ids["North"]])
    assert (
        service.call("list_connections", alone, project_id=ids["North"], concept_id="concepts/acme")["items"]
        == []
    )
    assert refused(service, alone, "get_topic", topic="acme")["error"]["code"] == "TOPIC_NOT_FOUND"
    assert (
        refused(service, alone, "list_connections", project_id=ids["South"], concept_id="concepts/acme")[
            "error"
        ]["code"]
        == "PROJECT_NOT_FOUND"
    )
    # Turning participation off hides the connections; turning it on again shows them.
    client.patch(f"/api/projects/{ids['South']}", json={"connected": False})
    assert workspace.connections(OWNER, "accepted") == []
    assert (
        service.call("list_connections", both, project_id=ids["North"], concept_id="concepts/acme")["items"]
        == []
    )
    client.patch(f"/api/projects/{ids['South']}", json={"connected": True})
    assert len(workspace.connections(OWNER, "accepted")) == 1
    client.patch(f"/api/projects/{ids['South']}", json={"archived": True})
    assert workspace.topics(OWNER) == []


async def test_graphs_show_connections_between_projects(client, setup):
    ids, workspace = setup
    run = workspace.start()
    await workspace.run(run["id"])
    workspace.decide(workspace.connections(OWNER, "proposed")[0]["id"], True)
    graph = client.get(f"/api/projects/{ids['North']}/graph").json()
    external = [n for n in graph["nodes"] if n.get("external")]
    assert [(n["project_name"], n["concept_id"]) for n in external] == [("South", "concepts/acme")]
    crossing = [e for e in graph["edges"] if e["kind"] == "connection"]
    assert [({e["source"], e["target"]}, e["relation"]) for e in crossing] == [
        ({"concepts/acme", external[0]["id"]}, "same_topic")
    ]
    whole = client.get("/api/workspace/graph").json()
    assert {n["project_name"] for n in whole["nodes"]} == {"North", "South"}
    assert [e["relation"] for e in whole["edges"] if e["kind"] == "connection"] == ["same_topic"]


def test_starting_needs_two_connected_projects(client):
    p = client.post("/api/projects", json={"name": "Solo"}).json()["id"]
    client.patch(f"/api/projects/{p}", json={"connected": True})
    assert client.post("/api/workspace/runs", json={"confirm": True}).status_code == 400


def test_see_also_goes_before_the_footnotes():
    body = "# A\n\nFact.[^s]\n\n[^s]: Source."
    once = add_see_also(body, "p", "concepts/b", "B [x]")
    assert once == "# A\n\nFact.[^s]\n\n## See also\n\n- [B x](mace://p/concepts/b)\n\n[^s]: Source.\n"
    twice = add_see_also(once, "p", "concepts/c", "C")
    assert "- [B x](mace://p/concepts/b)\n- [C](mace://p/concepts/c)\n" in twice
    assert add_see_also(twice, "p", "concepts/c", "C") == twice
    # A title cannot add a link or an autolink of its own.
    sneaky = add_see_also(body, "p", "concepts/d", "D <https://x.example> \\")
    assert "- [D \\<https://x.example> \\\\](mace://p/concepts/d)" in sneaky


async def test_the_header_and_bell_show_a_connection_run_and_its_proposals(client, setup):
    from mace import waiting

    ids, workspace = setup
    jobs = client.app.state.service.jobs
    run = workspace.start()
    active = waiting.active(jobs, workspace)
    item = next(i for i in active["items"] if i["kind"] == "connections")
    assert item["job_id"] == run["id"] and item["project_id"] is None
    assert active["counts"]["queued"] >= 1

    await workspace.run(run["id"])
    active = waiting.active(jobs, workspace)
    assert not any(i["kind"] == "connections" for i in active["items"])
    summary = workspace.owner_summary()
    names = {r["project_name"]: r["count"] for r in summary["reviews"]}
    assert names.get("North") and names.get("South") and "Away" not in names
    assert summary["failed"] is None


def test_a_failed_connection_run_waits_in_the_bell_until_the_next_one(client, setup):
    _, workspace = setup
    run = workspace.start()
    run.update(state="failed", error="The model was unavailable.", finished_at=run["created_at"])
    workspace._save_run(run)
    assert workspace.owner_summary()["failed"]["error"] == "The model was unavailable."
    workspace.start()
    assert workspace.owner_summary()["failed"] is None
