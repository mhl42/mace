"""Improve: one reviewed restructuring per topic folder, from its pages and the sources they cite."""

import json

import pytest
from engine_fakes import Recorder, ingest, job_state, project

from mace.provider import IMPROVE_INSTRUCTIONS, IMPROVE_PART_NOTE, improve_instructions
from mace.store import snapshot_source_id


@pytest.fixture(autouse=True)
def no_provider_keys(monkeypatch):
    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)


def write(client, pid, cid, body, title=None):
    title = title or cid.rsplit("/", 1)[-1].title()
    markdown = f"---\ntype: Concept\ntitle: {title}\n---\n\n# {title}\n\n{body}\n"
    response = client.post(f"/api/projects/{pid}/pages", json={"concept_id": cid, "markdown": markdown})
    assert response.status_code == 200, response.text


class Improver(Recorder):
    """Renames concepts/b/zed's page to a new ID, keeping its fact cited to the page's snapshot."""

    def __init__(self, credentials=None):
        super().__init__(credentials=credentials)
        self.inputs = []

    async def structured(self, content, instructions, schema):
        payload = json.loads(content)
        self.inputs.append((payload, instructions))
        snap = next(e for e in payload["evidence"] if e.get("kind") == "page_snapshot")
        sid = snap["id"]
        return {
            "pages": [
                {
                    "concept_id": "concepts/b/renamed",
                    "title": "Renamed",
                    "type": "Concept",
                    "description": "The renamed page.",
                    "tags": [],
                    "body": f"# Renamed\n\n## Facts\n\nZed is a letter.[^{sid}]\n\n[^{sid}]: Earlier text of the page.",
                    "source_ids": [sid],
                }
            ],
            "retired": [
                {
                    "concept_id": "concepts/b/zed",
                    "merged_into": "concepts/b/renamed",
                    "reason": "Clearer name.",
                }
            ],
            "warnings": ["Unsupported claim needing evidence: concepts/b/renamed: Zed is a letter."],
            "needs_review": False,
        }, {"total_tokens": 42}


async def test_folders_and_an_estimate_per_folder_without_a_model_call(paired):
    client, app = paired
    provider = app.state.jobs.provider = Improver()
    provider.by_title = True
    pid = project(client)
    assert (await ingest(client, app, pid, "one", "Evidence one."))["state"] == "completed"
    write(client, pid, "concepts/a/first", "First.")
    write(client, pid, "concepts/a/sub/second", "Second.")
    write(client, pid, "concepts/b/zed", "Zed is a letter.")
    assert client.get(f"/api/projects/{pid}/folders").json()["items"] == [
        {"folder": "concepts", "pages": 1},
        {"folder": "concepts/a", "pages": 2},
        {"folder": "concepts/b", "pages": 1},
    ]
    jobs_before = client.get(f"/api/projects/{pid}/jobs").json()["items"]
    calls_before = len(provider.calls)

    estimate = client.post(f"/api/projects/{pid}/improve", json={"scope": "all"}).json()
    folders = {f["folder"]: f for f in estimate["folders"]}
    assert set(folders) == {"concepts", "concepts/a", "concepts/b"}
    assert folders["concepts"]["sources"] == 1 and folders["concepts"]["pages"] == 1
    assert folders["concepts"]["include_subfolders"] is False
    assert folders["concepts/a"]["pages"] == 2 and folders["concepts/a"]["include_subfolders"] is True
    assert all(f["model_calls"] == 1 and f["input_bytes"] > 0 for f in estimate["folders"])
    assert estimate["model_calls"] == 3 and estimate["too_large"] == []
    assert estimate["input_bytes"] == sum(f["input_bytes"] for f in estimate["folders"])
    assert estimate["approx_input_tokens"] == -(-estimate["input_bytes"] // 4)
    assert {"max_output_tokens", "model", "note"} <= set(estimate)
    assert provider.inputs == [] and len(provider.calls) == calls_before
    assert len(client.get(f"/api/projects/{pid}/jobs").json()["items"]) == len(jobs_before)

    chosen = client.post(f"/api/projects/{pid}/improve", json={"scope": "folders", "folders": ["concepts/b"]})
    assert [f["folder"] for f in chosen.json()["folders"]] == ["concepts/b"]
    unknown = client.post(
        f"/api/projects/{pid}/improve", json={"scope": "folders", "folders": ["concepts/x"]}
    )
    assert unknown.status_code == 400
    empty = client.post(f"/api/projects/{pid}/improve", json={"scope": "folders"})
    assert empty.status_code == 400
    assert client.post(f"/api/projects/{pid}/improve", json={"scope": "some"}).status_code == 422


async def test_a_folder_too_large_is_split_by_subfolder_and_a_page_group_too_large_left_out(paired):
    client, app = paired
    credentials = app.state.credentials
    # The output budget is ample here: only the input budget splits.
    credentials.save_settings(provider="local", model="small", input_budget=200_000, output_budget=100_000)
    app.state.jobs.provider = Improver(credentials=credentials)
    pid = project(client)
    write(client, pid, "concepts/a/small", "Small.")
    write(client, pid, "concepts/a/sub/one", "One. " + "x" * 4000)
    write(client, pid, "concepts/a/sub/two", "Two. " + "y" * 4000)
    whole = client.post(f"/api/projects/{pid}/improve", json={"scope": "folders", "folders": ["concepts/a"]})
    [item] = whole.json()["folders"]
    write(client, pid, "concepts/huge/page", "Huge. " + "z" * (item["input_bytes"] * 2))

    credentials.save_settings(input_budget=item["input_bytes"] - 1)
    estimate = client.post(f"/api/projects/{pid}/improve", json={"scope": "all"}).json()
    groups = [(f["folder"], f["include_subfolders"], f["pages"]) for f in estimate["folders"]]
    assert groups == [("concepts/a", False, 1), ("concepts/a/sub", True, 2)]
    # A single page too large for the input budget is left out by its concept ID.
    assert estimate["too_large"] == ["concepts/huge/page"]
    assert all(f["input_bytes"] <= estimate["input_budget"] for f in estimate["folders"])

    batch = client.post(f"/api/projects/{pid}/improve", json={"scope": "all", "confirm": True}).json()
    assert batch["skipped"] == ["concepts/huge/page"] and len(batch["job_ids"]) == 2
    titles = [job_state(client, pid, j)["title"] for j in batch["job_ids"]]
    assert titles == ["Reorganise concepts/a", "Reorganise concepts/a/sub"]


async def test_confirm_queues_a_batch_and_a_rename_is_reviewed_and_redirects_links(paired):
    client, app = paired
    provider = app.state.jobs.provider = Improver()
    pid = project(client)
    write(client, pid, "concepts/b/zed", "Zed is a letter.")
    write(client, pid, "concepts/c/links", "See [Zed](/concepts/b/zed.md) for the letter.")

    batch = client.post(
        f"/api/projects/{pid}/improve", json={"scope": "folders", "folders": ["concepts/b"], "confirm": True}
    ).json()
    assert batch["scope"] == "improve" and batch["state"] == "running" and len(batch["job_ids"]) == 1
    assert batch["progress"]["queued"] == 1
    [job_id] = batch["job_ids"]
    queued = job_state(client, pid, job_id)
    assert (
        queued["kind"] == "improve" and queued["folder"] == "concepts/b" and queued["batch_id"] == batch["id"]
    )
    listed = client.get(f"/api/projects/{pid}/batches").json()["items"]
    assert [b["id"] for b in listed] == [batch["id"]]

    await app.state.jobs.run(pid, job_id)
    held = job_state(client, pid, job_id)
    assert held["state"] == "needs_review", held
    assert any(
        "merges and removes pages: concepts/b/zed into concepts/b/renamed" in w for w in held["warnings"]
    )
    assert any("without supporting evidence" in w and "concepts/b/renamed" in w for w in held["warnings"])
    [(payload, instructions)] = provider.inputs
    assert instructions == IMPROVE_INSTRUCTIONS
    assert [p["concept_id"] for p in payload["existing_pages"]] == ["concepts/b/zed"]
    snapshot = snapshot_source_id("concepts/b/zed")
    assert [e["id"] for e in payload["evidence"]] == [snapshot]
    assert {i["concept_id"] for i in payload["wiki_map"]} >= {"concepts/b/zed", "concepts/c/links"}
    progress = client.get(f"/api/projects/{pid}/batches/{batch['id']}").json()
    assert progress["progress"]["in_review"] == 1 and progress["state"] == "finished"

    review = client.get(f"/api/projects/{pid}/jobs/{job_id}/review").json()
    revisions = {i["concept_id"]: i["expected_revision"] for i in review["items"]}
    accepted = client.post(
        f"/api/projects/{pid}/jobs/{job_id}/review", json={"accept": True, "expected_revisions": revisions}
    )
    assert accepted.status_code == 200, accepted.text
    assert job_state(client, pid, job_id)["state"] == "completed"
    assert client.get(f"/api/projects/{pid}/page", params={"concept_id": "concepts/b/zed"}).status_code == 404
    renamed = client.get(f"/api/projects/{pid}/page", params={"concept_id": "concepts/b/renamed"}).json()
    assert "Zed is a letter." in renamed["markdown"] and renamed["support"] == "unsupported"
    links = client.get(f"/api/projects/{pid}/page", params={"concept_id": "concepts/c/links"}).json()
    assert "/concepts/b/renamed.md" in links["markdown"]


async def test_improve_jobs_cancel_with_their_batch_and_are_owner_only(paired):
    client, app = paired
    app.state.jobs.provider = Improver()
    pid = project(client)
    write(client, pid, "concepts/b/zed", "Zed.")
    batch = client.post(f"/api/projects/{pid}/improve", json={"confirm": True}).json()
    # The same folder is not queued twice while its job waits.
    again = client.post(f"/api/projects/{pid}/improve", json={"confirm": True}).json()
    assert again["job_ids"] == batch["job_ids"]
    cancelled = client.post(f"/api/projects/{pid}/batches/{batch['id']}/cancel").json()
    assert cancelled["state"] == "cancelled" and cancelled["progress"]["cancelled"] == 1
    tools = {t.name for t in await app.state.mcp.list_tools()}
    assert "suggest_merges" in tools and not any("improve" in name for name in tools)


async def test_the_model_gets_the_text_of_the_sources_the_pages_cite(paired):
    client, app = paired
    recorder = Recorder(by_title=True)
    app.state.jobs.provider = recorder
    pid = project(client)
    first = await ingest(client, app, pid, "one", "Evidence one says the sky is blue.")
    seen = []

    async def structured(content, instructions, schema):
        seen.append(json.loads(content))
        return {"pages": [], "retired": [], "warnings": ["Nothing to change."], "needs_review": False}, {}

    recorder.structured = structured
    batch = client.post(f"/api/projects/{pid}/improve", json={"confirm": True}).json()
    [job_id] = batch["job_ids"]
    await app.state.jobs.run(pid, job_id)
    done = job_state(client, pid, job_id)
    assert done["state"] == "completed" and "The model proposed no improvements." in done["warnings"]
    [payload] = seen
    [source] = payload["evidence"]
    assert source["id"] == first["source_id"] and "sky is blue" in source["text"]
    assert [p["concept_id"] for p in payload["existing_pages"]] == ["concepts/one"]


def test_long_source_texts_are_shortened_to_fit():
    from mace.jobs import _fit_texts
    from mace.util import token_count

    items = [
        {"id": "small", "text": "short"},
        {"id": "big", "text": "b" * 10_000},
        {"id": "bigger", "text": "c" * 20_000},
    ]
    assert _fit_texts([dict(i) for i in items], 100_000) == []
    shortened = _fit_texts(items, 8_000)
    assert shortened == ["big", "bigger"] and items[0]["text"] == "short"
    assert sum(token_count(i) for i in items) <= 8_000 and items[1]["truncated"]


def flat_folder(client, pid, count, body="Fact."):
    ids = [f"concepts/flat/p{n:02d}" for n in range(1, count + 1)]
    # Written out of order: parts follow concept-ID order, not the order pages were written in.
    for cid in reversed(ids):
        write(client, pid, cid, body)
    return ids


async def test_a_flat_folder_over_the_page_cap_is_improved_in_ordered_parts(paired, monkeypatch):
    client, app = paired
    app.state.jobs.provider = Improver()
    monkeypatch.setattr("mace.jobs.IMPROVE_MAX_PAGES", 2)
    pid = project(client)
    ids = flat_folder(client, pid, 5)
    write(client, pid, "concepts/other/one", "One.")

    estimate = client.post(f"/api/projects/{pid}/improve", json={"scope": "all"}).json()
    parts = [f for f in estimate["folders"] if f["folder"] == "concepts/flat"]
    assert [f["pages_ids"] for f in parts] == [ids[0:2], ids[2:4], ids[4:5]]
    assert [(f["part"], f["parts"]) for f in parts] == [(1, 3), (2, 3), (3, 3)]
    assert all(f["include_subfolders"] is False and f["model_calls"] == 1 for f in parts)
    assert [f["pages"] for f in parts] == [2, 2, 1]
    [other] = [f for f in estimate["folders"] if f["folder"] == "concepts/other"]
    assert other["pages_ids"] is None and other["part"] is None and other["parts"] is None
    assert estimate["model_calls"] == 4 and estimate["too_large"] == []
    assert "in parts" in estimate["note"]


async def test_the_output_budget_splits_a_folder_and_one_oversize_page_is_left_out(paired, monkeypatch):
    client, app = paired
    app.state.jobs.provider = Improver()
    pid = project(client)
    ids = flat_folder(client, pid, 4, "Fact. " + "x" * 3000)
    whole = client.post(f"/api/projects/{pid}/improve", json={"scope": "all"}).json()
    [item] = whole["folders"]
    assert item["pages_ids"] is None and item["pages"] == 4

    # Room for the output of about two of these pages: the folder is improved in two parts.
    monkeypatch.setattr("mace.jobs.FALLBACK_OUTPUT_BUDGET", 2 * 2 * 3300)
    split = client.post(f"/api/projects/{pid}/improve", json={"scope": "all"}).json()
    assert [f["pages_ids"] for f in split["folders"]] == [ids[0:2], ids[2:4]]
    assert [f["part"] for f in split["folders"]] == [1, 2]

    # A page that alone does not fit the input budget is left out by its ID; the rest still run.
    write(client, pid, "concepts/flat/p99", "Huge. " + "z" * 60_000)
    monkeypatch.setattr("mace.jobs.FALLBACK_INPUT_BUDGET", 50_000)
    big = client.post(f"/api/projects/{pid}/improve", json={"scope": "all"}).json()
    assert big["too_large"] == ["concepts/flat/p99"]
    assert [p for f in big["folders"] for p in f["pages_ids"]] == ids


async def test_a_confirmed_run_queues_one_job_for_the_parts_and_a_part_sees_only_its_pages(
    paired, monkeypatch
):
    client, app = paired
    provider = app.state.jobs.provider = Improver()
    monkeypatch.setattr("mace.jobs.IMPROVE_MAX_PAGES", 2)
    pid = project(client)
    ids = flat_folder(client, pid, 3)

    batch = client.post(f"/api/projects/{pid}/improve", json={"scope": "all", "confirm": True}).json()
    # The parts of a folder are one job, reviewed as one proposal.
    [job_id] = batch["job_ids"]
    job = job_state(client, pid, job_id)
    assert job["title"] == "Reorganise concepts/flat · 2 parts"
    assert job["part_pages"] == [ids[0:2], ids[2:3]] and job["parts"] == 2
    assert job["concept_ids"] == ids
    # Confirming again while it waits queues nothing twice.
    again = client.post(f"/api/projects/{pid}/improve", json={"scope": "all", "confirm": True}).json()
    assert again["job_ids"] == batch["job_ids"]

    # The first part may not retire a page of the second part, even into a page it writes.
    first = ids[0]
    snap = snapshot_source_id(first)

    async def structured(content, instructions, schema):
        provider.inputs.append((json.loads(content), instructions))
        return {
            "pages": [
                {
                    "concept_id": first,
                    "title": "P01",
                    "type": "Concept",
                    "description": "The first page.",
                    "tags": [],
                    "body": f"# P01\n\nFact.[^{snap}]\n\n[^{snap}]: Earlier text of the page.",
                    "source_ids": [snap],
                }
            ],
            "retired": [{"concept_id": ids[2], "merged_into": first, "reason": "Duplicate."}],
            "warnings": [],
            "needs_review": False,
        }, {}

    provider.structured = structured
    await app.state.jobs.run(pid, job_id)
    [(payload, instructions)] = provider.inputs
    assert [p["concept_id"] for p in payload["existing_pages"]] == ids[0:2]
    assert {e["id"] for e in payload["evidence"]} == {snapshot_source_id(c) for c in ids[0:2]}
    assert "earlier_parts" not in payload
    # The map still lists every page, so the part links to the others instead of duplicating them.
    assert {i["concept_id"] for i in payload["wiki_map"]} >= set(ids)
    assert instructions == improve_instructions(True) and IMPROVE_PART_NOTE in instructions
    failed = job_state(client, pid, job_id)
    assert failed["state"] == "failed", failed
    assert "may retire only pages it was given" in failed["error"]["message"]
    assert client.get(f"/api/projects/{pid}/page", params={"concept_id": ids[2]}).status_code == 200
    # Synthesizing it again keeps its parts.
    again = app.state.jobs.resynthesize_job(pid, job_id, "human:owner")
    assert (
        again["part_pages"] == [ids[0:2], ids[2:3]] and again["title"] == "Reorganise concepts/flat · 2 parts"
    )


async def test_a_part_job_from_before_grouping_still_runs_and_reads(paired, monkeypatch):
    client, app = paired
    provider = app.state.jobs.provider = Improver()
    pid = project(client)
    job = app.state.jobs.enqueue_improve(
        pid, "human:owner", "concepts/flat", False, concept_ids=["concepts/flat/gone"], part=2, parts=3
    )
    assert job["title"] == "Reorganise concepts/flat (part 2 of 3)" and "part_pages" not in job
    await app.state.jobs.run(pid, job["id"])
    done = job_state(client, pid, job["id"])
    assert done["state"] == "completed" and provider.inputs == []
    assert done["warnings"] == ["concepts/flat (part 2 of 3) has no pages to improve."]

    # A job saved by an earlier version keeps its title "Improve …" and still reads and lists.
    old = app.state.jobs.get(pid, job["id"], True)
    old.update(title="Improve concepts/flat (part 2 of 3)")
    app.state.jobs._save(old)
    assert job_state(client, pid, job["id"])["title"] == "Improve concepts/flat (part 2 of 3)"
    listed = client.get(f"/api/projects/{pid}/jobs").json()["items"]
    assert "Improve concepts/flat (part 2 of 3)" in [j["title"] for j in listed]


class Organiser(Recorder):
    """Moves a flat page about MACE into a new nested topic folder, under a shorter name."""

    def __init__(self, credentials=None):
        super().__init__(credentials=credentials)
        self.instructions = []

    async def structured(self, content, instructions, schema):
        payload = json.loads(content)
        self.instructions.append(instructions)
        sid = next(e for e in payload["evidence"] if e.get("kind") == "page_snapshot")["id"]
        return {
            "pages": [
                {
                    "concept_id": "concepts/oss/mace/agent-connections",
                    "title": "Agent connections",
                    "type": "Concept",
                    "description": "How agents connect to MACE.",
                    "tags": [],
                    "body": f"# Agent connections\n\nAgents connect over MCP.[^{sid}]\n\n[^{sid}]: Page text.",
                    "source_ids": [sid],
                }
            ],
            "retired": [
                {
                    "concept_id": "concepts/mace-agent-connections",
                    "merged_into": "concepts/oss/mace/agent-connections",
                    "reason": "Belongs with the other MACE pages.",
                }
            ],
            "warnings": [],
            "needs_review": False,
        }, {"total_tokens": 7}


async def test_reorganising_moves_a_protected_flat_page_into_a_new_topic_folder_after_review(paired):
    client, app = paired
    provider = app.state.jobs.provider = Organiser()
    pid = project(client)
    write(client, pid, "concepts/mace-agent-connections", "Agents connect over MCP.")
    write(client, pid, "concepts/overview", "See [connections](/concepts/mace-agent-connections.md).")
    page = client.get(f"/api/projects/{pid}/page", params={"concept_id": "concepts/mace-agent-connections"})
    protect = client.post(
        f"/api/projects/{pid}/protection",
        json={
            "concept_id": "concepts/mace-agent-connections",
            "expected_revision": page.json()["revision"],
            "protected": True,
        },
    )
    assert protect.status_code == 200, protect.text

    batch = client.post(
        f"/api/projects/{pid}/improve", json={"scope": "folders", "folders": ["concepts"], "confirm": True}
    ).json()
    [job_id] = batch["job_ids"]
    await app.state.jobs.run(pid, job_id)
    held = job_state(client, pid, job_id)
    assert held["state"] == "needs_review", held
    # The model is asked to organise pages into topic folders, not only allowed to.
    assert "Move each page that sits directly under concepts/" in provider.instructions[0]

    review = client.get(f"/api/projects/{pid}/jobs/{job_id}/review").json()
    revisions = {i["concept_id"]: i["expected_revision"] for i in review["items"]}
    accepted = client.post(
        f"/api/projects/{pid}/jobs/{job_id}/review", json={"accept": True, "expected_revisions": revisions}
    )
    assert accepted.status_code == 200, accepted.text
    moved = client.get(
        f"/api/projects/{pid}/page", params={"concept_id": "concepts/oss/mace/agent-connections"}
    )
    assert moved.status_code == 200 and "Agents connect over MCP." in moved.json()["markdown"]
    gone = client.get(f"/api/projects/{pid}/page", params={"concept_id": "concepts/mace-agent-connections"})
    assert gone.status_code == 404
    overview = client.get(f"/api/projects/{pid}/page", params={"concept_id": "concepts/overview"}).json()
    assert "/concepts/oss/mace/agent-connections.md" in overview["markdown"]


@pytest.mark.parametrize("protected", [True, False])
async def test_a_page_that_reorganising_moves_stays_as_protected_as_it_was(paired, protected):
    client, app = paired
    app.state.jobs.provider = Organiser()
    pid = project(client)
    write(client, pid, "concepts/mace-agent-connections", "Agents connect over MCP.")
    page = client.get(f"/api/projects/{pid}/page", params={"concept_id": "concepts/mace-agent-connections"})
    state = client.post(
        f"/api/projects/{pid}/protection",
        json={
            "concept_id": "concepts/mace-agent-connections",
            "expected_revision": page.json()["revision"],
            "protected": protected,
        },
    )
    assert state.status_code == 200 and state.json()["protected"] is protected, state.text

    batch = client.post(
        f"/api/projects/{pid}/improve", json={"scope": "folders", "folders": ["concepts"], "confirm": True}
    ).json()
    [job_id] = batch["job_ids"]
    await app.state.jobs.run(pid, job_id)
    accepted = client.post(f"/api/projects/{pid}/jobs/{job_id}/review", json={"accept": True})
    assert accepted.status_code == 200, accepted.text
    moved = client.get(
        f"/api/projects/{pid}/page", params={"concept_id": "concepts/oss/mace/agent-connections"}
    ).json()
    # Accepting the move as written neither lifts the owner's protection nor protects the page.
    assert moved["protected"] is protected
