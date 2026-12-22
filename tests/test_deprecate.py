"""Pages marked out of date: kept with their history, left out of search and context, pointing to a replacement."""

from test_agent_security import connect, page, pages, refused, review, setup  # noqa: F401

from mace.auth import OWNER


def make(service, project, cid, title, body):
    return service.call("create_page", OWNER, project_id=project, concept_id=cid, markdown=page(title, body))


def mark(client, project, cid, revision, **extra):
    return client.post(
        f"/api/projects/{project}/deprecation",
        json={"concept_id": cid, "expected_revision": revision, **extra},
    )


def test_the_owner_marks_a_page_out_of_date_and_back(setup):  # noqa: F811
    client, service, project = setup
    old = make(service, project, "concepts/pricing-2025", "Pricing 2025", "The zebra plan costs ten euros.")
    make(service, project, "concepts/pricing-2027", "Pricing 2027", "The current plans and their prices.")

    marked = mark(
        client,
        project,
        "concepts/pricing-2025",
        old["revision"],
        deprecated=True,
        reason="Prices changed in 2027.",
        replaced_by="concepts/pricing-2027",
    )
    assert marked.status_code == 200, marked.text
    page_now = marked.json()
    assert page_now["status"] == "deprecated" and page_now["replaced_by"] == "concepts/pricing-2027"
    assert "Out of date: replaced by concepts/pricing-2027 (Prices changed in 2027.)" in page_now["warnings"]
    assert page_now["metadata"]["mace"]["deprecated"]["by"] == "human:owner"
    # The page and its text stay; links to it keep working.
    assert "zebra plan" in page_now["body"] and "concepts/pricing-2025" in pages(service, project)

    # Search leaves it out and names the replacement; asked for, it is still found.
    found = service.call("search", OWNER, project_id=project, query="zebra")
    assert found["items"] == []
    assert found["out_of_date"] == [
        {
            "concept_id": "concepts/pricing-2025",
            "title": "Pricing 2025",
            "replaced_by": "concepts/pricing-2027",
        }
    ]
    inactive = service.call("search", OWNER, project_id=project, query="zebra", include_inactive=True)
    assert [i["concept_id"] for i in inactive["items"]] == ["concepts/pricing-2025"]
    assert "out_of_date" not in inactive

    # Context reads the replacement instead, from a search or from a seed page.
    context = service.call("get_context", OWNER, project_id=project, query="zebra")
    assert [p["concept_id"] for p in context["passages"]] == ["concepts/pricing-2027"]
    assert context["out_of_date"][0]["replaced_by"] == "concepts/pricing-2027"
    seeded = service.call(
        "get_context", OWNER, project_id=project, query="plans", seed_pages=["concepts/pricing-2025"]
    )
    assert "concepts/pricing-2025" not in [p["concept_id"] for p in seeded["passages"]]
    assert "concepts/pricing-2027" in [p["concept_id"] for p in seeded["passages"]]

    # Marked current again: back in search, with nothing of the mark left.
    back = mark(client, project, "concepts/pricing-2025", page_now["revision"], deprecated=False)
    assert back.status_code == 200, back.text
    assert back.json()["status"] == "stable" and back.json()["replaced_by"] is None
    assert "mace" not in back.json()["metadata"] or "deprecated" not in back.json()["metadata"]["mace"]
    assert [
        i["concept_id"] for i in service.call("search", OWNER, project_id=project, query="zebra")["items"]
    ] == ["concepts/pricing-2025"]
    history = client.get(f"/api/projects/{project}/history", params={"concept_id": "concepts/pricing-2025"})
    assert history.status_code == 200, history.text
    messages = [r.get("message") for r in history.json()["items"]]
    assert "Mark as out of date" in messages and "Mark as current" in messages


def test_a_replacement_is_a_current_knowledge_page_of_the_same_project(setup):  # noqa: F811
    client, service, project = setup
    old = make(service, project, "concepts/old", "Old", "Old text.")
    make(service, project, "concepts/gone", "Gone", "Text.")
    other = client.post("/api/projects", json={"name": "Elsewhere"}).json()["id"]
    make(service, other, "concepts/elsewhere", "Elsewhere", "Text.")

    def code(**extra):
        response = mark(client, project, "concepts/old", old["revision"], deprecated=True, **extra)
        return response.json()["error"]["code"] if response.status_code != 200 else "OK"

    assert code(replaced_by="concepts/old") == "VALIDATION_ERROR"
    assert code(replaced_by="concepts/missing") == "PAGE_NOT_FOUND"
    assert code(replaced_by="concepts/elsewhere") == "PAGE_NOT_FOUND"
    assert code(replaced_by="index") == "VALIDATION_ERROR"
    gone = service.call("read_page", OWNER, project_id=project, concept_id="concepts/gone")
    assert mark(client, project, "concepts/gone", gone["revision"], deprecated=True).status_code == 200
    assert code(replaced_by="concepts/gone") == "VALIDATION_ERROR"
    # A stale revision is refused, and a page that is current cannot be marked current.
    assert mark(client, project, "concepts/old", "stale", deprecated=True).status_code == 409
    response = mark(client, project, "concepts/old", old["revision"], deprecated=False)
    assert response.status_code == 422 or response.json()["error"]["code"] == "VALIDATION_ERROR"
    # Without a replacement the page is simply out of date.
    assert code(reason="No longer used.") == "OK"
    shown = service.call("read_page", OWNER, project_id=project, concept_id="concepts/old")
    assert shown["replaced_by"] is None and "Out of date (No longer used.)" in shown["warnings"]


def test_agents_propose_it_and_the_owner_decides(setup):  # noqa: F811
    client, service, project = setup
    _, agent = connect(client, capabilities=["pages"], direct_publish=True)
    make(service, project, "concepts/process", "Process", "Old process.")
    make(service, project, "concepts/process-v2", "Process v2", "New process.")
    args = {"project_id": project, "concept_id": "concepts/process"}

    assert refused(service, agent, "propose_page_deprecate", **args, reason="").code == "VALIDATION_ERROR"
    assert (
        refused(
            service, agent, "propose_page_deprecate", **args, reason="r", replaced_by="concepts/nope"
        ).code
        == "PAGE_NOT_FOUND"
    )
    assert refused(service, OWNER, "propose_page_deprecate", **args, reason="r").code == "FORBIDDEN"

    proposal = service.call(
        "propose_page_deprecate", agent, **args, reason="Replaced by v2.", replaced_by="concepts/process-v2"
    )
    # Even a connection that may publish directly waits for the owner.
    assert proposal["state"] == "needs_review"
    assert proposal["title"].startswith("Page marked out of date by")
    current = service.call("read_page", OWNER, **args)
    assert current["status"] == "stable"
    shown = review(client, project, proposal["id"])
    assert shown["agent_change"]["action"] == "deprecate"
    assert shown["agent_change"]["replaced_by"] == "concepts/process-v2"
    assert shown["agent_change"]["reason"] == "Replaced by v2."
    assert refused(service, agent, "propose_page_deprecate", **args, reason="again").code == "PAGE_IN_REVIEW"

    accepted = client.post(f"/api/projects/{project}/jobs/{proposal['id']}/review", json={"accept": True})
    assert accepted.status_code == 200, accepted.text
    done = service.call("read_page", OWNER, **args)
    assert done["status"] == "deprecated" and done["replaced_by"] == "concepts/process-v2"
    assert done["metadata"]["mace"]["deprecated"]["by"].startswith("agent:")
    assert (
        refused(service, agent, "propose_page_deprecate", **args, reason="again").code == "VALIDATION_ERROR"
    )


def test_an_agents_page_text_neither_sets_the_mark_nor_lifts_it(setup):  # noqa: F811
    client, service, project = setup
    _, direct = connect(client, "Direct", capabilities=["pages"], direct_publish=True)
    _, proposer = connect(client, "Proposer", capabilities=["pages"])
    args = {"project_id": project, "concept_id": "concepts/process"}
    # The agent wrote both pages, so the owner has not protected them: it publishes to them directly.
    old = service.call("create_page", direct, **args, markdown=page("Process", "The zebra process."))
    service.call(
        "create_page",
        direct,
        project_id=project,
        concept_id="concepts/process-v2",
        markdown=page("Process v2", "New process."),
    )
    marked = page("Process", "The zebra process.").replace(
        "---\n\n",
        "status: deprecated\nmace:\n  deprecated:\n    replaced_by: concepts/process-v2\n"
        "    by: human:owner\n---\n\n",
        1,
    )
    front_matter = [{"op": "set_front_matter", "front_matter": {"status": "deprecated"}}]
    for agent in (direct, proposer):
        for name, arguments in (
            ("update_page", {**args, "markdown": marked, "expected_revision": old["revision"]}),
            ("patch_page", {**args, "operations": front_matter, "expected_revision": old["revision"]}),
            ("create_page", {"project_id": project, "concept_id": "concepts/born-old", "markdown": marked}),
        ):
            error = refused(service, agent, name, **arguments)
            assert error.code == "VALIDATION_ERROR" and "propose_page_deprecate" in error.message, name
    current = service.call("read_page", OWNER, **args)
    assert current["status"] == "stable" and current["revision"] == old["revision"]
    assert "concepts/born-old" not in pages(service, project)
    found = service.call("search", OWNER, project_id=project, query="zebra")
    assert [i["concept_id"] for i in found["items"]] == ["concepts/process"]

    # The owner marks the page. Whatever the agent's text then says, the mark stays as the owner made it.
    response = mark(
        client,
        project,
        "concepts/process",
        old["revision"],
        deprecated=True,
        reason="Replaced.",
        replaced_by="concepts/process-v2",
    )
    assert response.status_code == 200, response.text
    owners = response.json()
    for text in (
        owners["markdown"].replace("zebra", "okapi"),
        owners["markdown"].replace("zebra", "quagga").replace("reason: Replaced.", "reason: Forged."),
        owners["markdown"].replace("zebra", "tapir").replace("status: deprecated", "status: stable"),
        page("Process", "The bongo process."),
    ):
        revision = service.call("read_page", OWNER, **args)["revision"]
        published = service.call("update_page", direct, **args, markdown=text, expected_revision=revision)
        assert published["state"] == "published" and "zebra" not in published["body"]
        assert published["status"] == "deprecated" and published["replaced_by"] == "concepts/process-v2"
        assert published["metadata"]["mace"]["deprecated"] == owners["metadata"]["mace"]["deprecated"]
    # Marked current again by the owner, the page is the agent's to edit again. Marking it draft
    # also takes it out of search and context, so that waits for the owner.
    back = mark(client, project, "concepts/process", published["revision"], deprecated=False)
    assert back.status_code == 200, back.text
    draft = service.call(
        "patch_page",
        direct,
        **args,
        expected_revision=back.json()["revision"],
        operations=[{"op": "set_front_matter", "front_matter": {"status": "draft"}}],
    )
    assert draft["state"] == "needs_review"
    assert service.call("read_page", OWNER, **args)["status"] == "stable"
