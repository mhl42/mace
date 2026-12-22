"""A folder too large for one call: its parts run in order, see each other, and are reviewed as one."""

import json

import pytest
from engine_fakes import Recorder, job_state, project

from mace.store import snapshot_source_id


@pytest.fixture(autouse=True)
def no_provider_keys(monkeypatch):
    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)


def write(client, pid, cid, body):
    title = cid.rsplit("/", 1)[-1].title()
    markdown = f"---\ntype: Concept\ntitle: {title}\n---\n\n# {title}\n\n{body}\n"
    response = client.post(f"/api/projects/{pid}/pages", json={"concept_id": cid, "markdown": markdown})
    assert response.status_code == 200, response.text


def flat(n):
    return f"concepts/flat/p{n:02d}"


def item(cid, text, cites, links=""):
    sid = snapshot_source_id(cites)
    title = cid.rsplit("/", 1)[-1].title()
    return {
        "concept_id": cid,
        "title": title,
        "type": "Concept",
        "description": f"About {title}.",
        "tags": [],
        "body": f"# {title}\n\n{text}[^{sid}]{links}\n\n[^{sid}]: Page text.",
        "source_ids": [sid],
    }


B, C = "concepts/flat/topic/b", "concepts/flat/topic/c"

# Part 1 moves p01 to b and revises p02. Part 2 revises p02 again, links p03 to p01's old ID and merges p04
# into p03. Part 3 moves b on to c (a chain) and links c to p04's old ID.
REPLIES = {
    1: {
        "pages": [item(B, "Alpha.", flat(1)), item(flat(2), "Two, first version.", flat(2))],
        "retired": [{"concept_id": flat(1), "merged_into": B, "reason": "Topic folder."}],
        "warnings": ["First note."],
    },
    2: {
        "pages": [
            item(flat(2), "Two, second version.", flat(2)),
            item(flat(3), "Three.", flat(3), " See [alpha](/concepts/flat/p01.md)."),
        ],
        "retired": [{"concept_id": flat(4), "merged_into": flat(3), "reason": "Duplicate."}],
        "warnings": [],
    },
    3: {
        "pages": [
            item(C, "Alpha.", flat(1), " See [four](/concepts/flat/p04.md)."),
            item(flat(5), "Five.", flat(5)),
        ],
        "retired": [{"concept_id": B, "merged_into": C, "reason": "Better name."}],
        "warnings": ["Third note."],
    },
}


class Parts(Recorder):
    """Answers each part from REPLIES; records every input and what MACE shows while a part runs."""

    def __init__(self, jobs, pid, fail=()):
        super().__init__()
        self.jobs, self.pid, self.fail = jobs, pid, set(fail)
        self.inputs, self.seen = [], []

    async def structured(self, content, instructions, schema):
        payload = json.loads(content)
        self.inputs.append(payload)
        [running] = self.jobs.active()["items"]
        part = running.get("part") or 1
        if len(self.inputs) in self.fail:
            return {
                "pages": [{"concept_id": "nowhere"}],
                "retired": [],
                "warnings": [],
                "needs_review": False,
            }, {}
        batch = self.jobs.list_batches(self.pid)["items"][0]
        self.seen.append(
            {
                "reviews": self.jobs.reviews(),
                "part": (running.get("part"), running.get("parts")),
                "groups": batch["progress"]["groups"],
            }
        )
        return {**REPLIES[part], "needs_review": False}, {"total_tokens": part}


def setup(client, app, monkeypatch, fail=()):
    monkeypatch.setattr("mace.jobs.IMPROVE_MAX_PAGES", 2)
    pid = project(client)
    for n in range(1, 6):
        write(client, pid, flat(n), f"Fact {n}.")
    provider = app.state.jobs.provider = Parts(app.state.jobs, pid, fail)
    batch = client.post(f"/api/projects/{pid}/improve", json={"scope": "all", "confirm": True}).json()
    [job_id] = batch["job_ids"]
    return pid, job_id, provider


async def test_parts_run_in_order_see_each_other_and_are_reviewed_as_one(paired, monkeypatch):
    client, app = paired
    pid, job_id, provider = setup(client, app, monkeypatch)
    assert job_state(client, pid, job_id)["title"] == "Reorganise concepts/flat · 3 parts"
    await app.state.jobs.run(pid, job_id)

    first, second, third = provider.inputs
    assert [p["concept_id"] for p in first["existing_pages"]] == [flat(1), flat(2)]
    assert [p["concept_id"] for p in second["existing_pages"]] == [flat(3), flat(4)]
    assert "earlier_parts" not in first
    # Part 2 gets part 1's proposal in full, and the map as part 1 leaves it.
    earlier = second["earlier_parts"]
    assert {p["concept_id"]: p["body"] for p in earlier["pages"]}[B].startswith("# B\n\nAlpha.")
    assert earlier["retired"] == [{"concept_id": flat(1), "merged_into": B}]
    mapped = {i["concept_id"] for i in second["wiki_map"]}
    assert B in mapped and flat(1) not in mapped
    # Part 3 sees both earlier parts: the later version of p02, and both moves.
    pages = {p["concept_id"]: p for p in third["earlier_parts"]["pages"]}
    assert "second version" in pages[flat(2)]["body"] and set(pages) == {B, flat(2), flat(3)}
    assert third["earlier_parts"]["retired"] == [
        {"concept_id": flat(1), "merged_into": B},
        {"concept_id": flat(4), "merged_into": flat(3)},
    ]

    # Nothing waits for review while the parts run; progress names the part.
    assert all(s["reviews"] == [] for s in provider.seen)
    assert [s["part"] for s in provider.seen] == [(1, 3), (2, 3), (3, 3)]
    assert [(g["part"], g["parts"]) for s in provider.seen for g in s["groups"]] == [(1, 3), (2, 3), (3, 3)]

    held = job_state(client, pid, job_id)
    assert held["state"] == "needs_review", held
    [listed] = app.state.jobs.reviews()
    assert listed["job_id"] == job_id and listed["title"] == "Reorganise concepts/flat · 3 parts"
    assert sorted(listed["pages"]) == sorted([flat(2), flat(3), flat(5), C])
    assert sorted(listed["retired"]) == [flat(1), flat(4)]
    assert "Part 1: First note." in held["warnings"] and "Part 3: Third note." in held["warnings"]
    assert any(
        "Written by more than one part" in w and f"{flat(2)} (parts 1, 2)" in w for w in held["warnings"]
    )

    review = client.get(f"/api/projects/{pid}/jobs/{job_id}/review").json()
    after = {i["concept_id"]: i["after"] for i in review["items"]}
    # The later part wins; links point to the final IDs; the chain p01 → b → c collapses to p01 → c.
    assert "second version" in after[flat(2)]
    assert "/concepts/flat/topic/c.md" in after[flat(3)] and "/concepts/flat/p01.md" not in after[flat(3)]
    assert "/concepts/flat/p03.md" in after[C]
    assert {i["concept_id"]: i.get("merged_into") for i in review["items"] if i.get("retired")} == {
        flat(1): C,
        flat(4): flat(3),
    }
    assert B not in after
    units = {u["unit"]: u for u in review["units"]}
    assert units[flat(2)]["parts"] == [1, 2] and units[flat(3)]["parts"] is None
    assert units[flat(3)]["needs"] == [C]


async def test_accepting_a_page_that_links_to_a_moved_page_accepts_the_move(paired, monkeypatch):
    client, app = paired
    pid, job_id, _ = setup(client, app, monkeypatch)
    await app.state.jobs.run(pid, job_id)
    decide = f"/api/projects/{pid}/jobs/{job_id}/review/pages"

    # Accepting p03 and rejecting the page it links to, in one request, is refused.
    both = client.post(
        decide,
        json={
            "decisions": [
                {"concept_id": flat(3), "decision": "accept"},
                {"concept_id": C, "decision": "reject"},
            ]
        },
    )
    assert both.status_code == 400 and "accept or reject them together" in both.text

    accepted = client.post(decide, json={"decisions": [{"concept_id": flat(3), "decision": "accept"}]})
    assert accepted.status_code == 200, accepted.text
    # The move p01 → c came with it: p03's link leads somewhere.
    page = client.get(f"/api/projects/{pid}/page", params={"concept_id": C})
    assert page.status_code == 200
    assert client.get(f"/api/projects/{pid}/page", params={"concept_id": flat(1)}).status_code == 404
    decided = {
        u["unit"]: u["decision"]
        for u in client.get(f"/api/projects/{pid}/jobs/{job_id}/review").json()["units"]
    }
    assert decided[flat(3)] == decided[C] == "accepted" and decided[flat(2)] is None


async def test_rejecting_a_moved_page_rejects_the_pages_that_link_to_it(paired, monkeypatch):
    client, app = paired
    pid, job_id, _ = setup(client, app, monkeypatch)
    await app.state.jobs.run(pid, job_id)
    rejected = client.post(
        f"/api/projects/{pid}/jobs/{job_id}/review/pages",
        json={"decisions": [{"concept_id": C, "decision": "reject"}]},
    )
    assert rejected.status_code == 200, rejected.text
    decided = {
        u["unit"]: u["decision"]
        for u in client.get(f"/api/projects/{pid}/jobs/{job_id}/review").json()["units"]
    }
    assert decided[C] == decided[flat(3)] == "rejected" and decided[flat(5)] is None
    assert client.get(f"/api/projects/{pid}/page", params={"concept_id": flat(1)}).status_code == 200
    # Accept all stays one publication of what is left.
    done = client.post(f"/api/projects/{pid}/jobs/{job_id}/review", json={"accept": True})
    assert done.status_code == 200, done.text
    assert job_state(client, pid, job_id)["review_outcome"] == "partial"
    assert client.get(f"/api/projects/{pid}/page", params={"concept_id": C}).status_code == 404


async def test_a_failed_part_stops_the_run_and_a_retry_resumes_there(paired, monkeypatch):
    client, app = paired
    pid, job_id, provider = setup(client, app, monkeypatch, fail={2})
    await app.state.jobs.run(pid, job_id)
    failed = job_state(client, pid, job_id)
    assert failed["state"] == "failed" and failed["part"] == 2, failed
    assert len(provider.inputs) == 2 and app.state.jobs.reviews() == []

    app.state.jobs.retry(pid, job_id)
    await app.state.jobs.run(pid, job_id)
    # Part 1 is not asked again: the retry starts at part 2, which still sees part 1's proposal.
    assert len(provider.inputs) == 4
    assert [p["concept_id"] for p in provider.inputs[2]["existing_pages"]] == [flat(3), flat(4)]
    assert provider.inputs[2]["earlier_parts"]["retired"] == [{"concept_id": flat(1), "merged_into": B}]
    assert job_state(client, pid, job_id)["state"] == "needs_review"


async def test_cancelling_the_run_cancels_every_part(paired, monkeypatch):
    client, app = paired
    pid, job_id, provider = setup(client, app, monkeypatch)
    batch = app.state.jobs.list_batches(pid)["items"][0]
    original = provider.structured

    async def cancel_during_part_two(content, instructions, schema):
        reply = await original(content, instructions, schema)
        if len(provider.inputs) == 2:
            app.state.jobs.cancel_batch(pid, batch["id"])
        return reply

    provider.structured = cancel_during_part_two
    await app.state.jobs.run(pid, job_id)
    cancelled = job_state(client, pid, job_id)
    assert cancelled["state"] == "cancelled" and len(provider.inputs) == 2
    assert app.state.jobs.reviews() == []
    assert app.state.jobs.get_batch(pid, batch["id"])["progress"]["cancelled"] == 1


async def test_sources_that_touch_the_folder_wait_while_the_parts_run(paired, monkeypatch):
    client, app = paired
    pid, job_id, _ = setup(client, app, monkeypatch)
    jobs = app.state.jobs
    # Queued or running, the run holds the folder's pages like a proposal in review.
    blockers = jobs._blockers(pid, {flat(5)}, set())
    assert [b["job_id"] for b in blockers] == [job_id]
    await jobs.run(pid, job_id)
    assert [b["job_id"] for b in jobs._blockers(pid, {flat(5)}, set())] == [job_id]
    client.post(f"/api/projects/{pid}/jobs/{job_id}/review", json={"accept": False})
    assert jobs._blockers(pid, {flat(5)}, set()) == []


async def test_a_folder_in_one_part_runs_as_before(paired, monkeypatch):
    client, app = paired
    pid = project(client)
    write(client, pid, flat(1), "Fact 1.")
    write(client, pid, flat(2), "Fact 2.")
    provider = app.state.jobs.provider = Parts(app.state.jobs, pid)
    batch = client.post(f"/api/projects/{pid}/improve", json={"scope": "all", "confirm": True}).json()
    [job_id] = batch["job_ids"]
    job = job_state(client, pid, job_id)
    assert job["title"] == "Reorganise concepts/flat" and "part_pages" not in job and job["part"] is None
    await app.state.jobs.run(pid, job_id)
    [payload] = provider.inputs
    assert "earlier_parts" not in payload
    assert provider.seen[0]["groups"] == []
    assert job_state(client, pid, job_id)["state"] == "needs_review"


async def test_a_restart_during_a_part_keeps_the_parts_that_replied(paired, monkeypatch):
    client, app = paired
    pid, job_id, _ = setup(client, app, monkeypatch)
    jobs = app.state.jobs
    stage = app.state.store.project_dir(pid) / "staging" / job_id
    job = jobs.get(pid, job_id, True)
    job.update(state="synthesizing", stage="synthesizing", part=2)
    (stage / "part-1.json").write_text("{}")
    jobs._reconcile(dict(job))
    # The call for part 2 may have been charged: the owner retries explicitly; part 1 stays.
    stopped = jobs.get(pid, job_id, True)
    assert stopped["state"] == "failed" and stopped["error"]["code"] == "PROVIDER_OUTCOME_UNKNOWN"
    jobs.retry(pid, job_id)
    assert (stage / "part-1.json").exists()
    # A part whose reply was saved before the stop runs on from there.
    (stage / "part-2.json").write_text("{}")
    jobs._reconcile(dict(job))
    assert jobs.get(pid, job_id, True)["state"] == "queued"


def test_a_job_held_by_a_running_reorganise_says_it_waits_for_it_to_finish():
    from mace.jobs import Jobs

    text = Jobs._wait_text(
        [
            {
                "job_id": "a",
                "title": "Reorganise concepts · 3 parts",
                "concept_ids": ["concepts/x"],
                "in_review": False,
            },
            {"job_id": "b", "title": "plan.txt", "concept_ids": ["concepts/y"], "in_review": True},
        ]
    )
    assert text == (
        "Waiting for your review of concepts/y (in “plan.txt”). "
        "Waiting for “Reorganise concepts · 3 parts” to finish: it is changing the same pages."
    )


async def test_a_part_cannot_replace_a_page_it_was_not_shown(paired, monkeypatch):
    client, app = paired
    pid, job_id, _ = setup(client, app, monkeypatch)
    # Part 2 writes under the ID of p01, a page only part 1 was given (and did not rewrite).
    replies = {
        1: {"pages": [item(flat(2), "Two, revised.", flat(2))], "retired": [], "warnings": []},
        2: {
            "pages": [item(flat(1), "Written without seeing the page.", flat(3))],
            "retired": [],
            "warnings": [],
        },
        3: {"pages": [item(flat(5), "Five.", flat(5))], "retired": [], "warnings": []},
    }
    monkeypatch.setitem(REPLIES, 1, replies[1])
    monkeypatch.setitem(REPLIES, 2, replies[2])
    monkeypatch.setitem(REPLIES, 3, replies[3])
    await app.state.jobs.run(pid, job_id)
    held = job_state(client, pid, job_id)
    assert held["state"] == "needs_review", held
    review = client.get(f"/api/projects/{pid}/jobs/{job_id}/review").json()
    outdated = {i["concept_id"]: i["outdated"] for i in review["items"]}
    assert outdated == {flat(1): True, flat(2): False, flat(5): False}
    assert any(f"Part 2 wrote {flat(1)}" in w for w in held["warnings"])
    [listed] = app.state.jobs.reviews()
    assert listed["outdated_pages"] == [flat(1)]
    decide = f"/api/projects/{pid}/jobs/{job_id}/review/pages"
    refused = client.post(decide, json={"decisions": [{"concept_id": flat(1), "decision": "accept"}]})
    assert refused.status_code == 409 and "which the model did not see" in refused.text
    assert "Fact 1." in client.get(f"/api/projects/{pid}/page", params={"concept_id": flat(1)}).text
    # The part's other pages, and the other parts', are accepted as usual.
    accepted = client.post(decide, json={"decisions": [{"concept_id": flat(5), "decision": "accept"}]})
    assert accepted.status_code == 200, accepted.text


class Splitting(Recorder):
    """Splits every page it is given into `each` pages; `each` for one call may be set apart."""

    def __init__(self, each, first=None):
        super().__init__()
        self.each, self.first, self.count = each, first, 0

    async def structured(self, content, instructions, schema):
        self.count += 1
        each = self.first if self.count == 1 and self.first else self.each
        pages = [
            item(f"{p['concept_id']}/s{n:02d}", f"Fact {n}.", p["concept_id"])
            for p in json.loads(content)["existing_pages"]
            for n in range(each)
        ]
        return {"pages": pages, "retired": [], "warnings": [], "needs_review": False}, {"total_tokens": 1}


async def test_parts_may_change_more_pages_together_than_one_reply_may(paired, monkeypatch):
    client, app = paired
    pid, job_id, _ = setup(client, app, monkeypatch)
    provider = app.state.jobs.provider = Splitting(12)  # Parts of 24, 24 and 12 pages.
    await app.state.jobs.run(pid, job_id)
    held = job_state(client, pid, job_id)
    assert held["state"] == "needs_review", held
    assert provider.count == 3
    review = client.get(f"/api/projects/{pid}/jobs/{job_id}/review").json()
    assert len(review["items"]) == 60
    decisions = [{"concept_id": i["concept_id"], "decision": "accept"} for i in review["items"]]
    done = client.post(f"/api/projects/{pid}/jobs/{job_id}/review/pages", json={"decisions": decisions})
    assert done.status_code == 200, done.text
    assert job_state(client, pid, job_id)["state"] == "completed"


async def test_one_part_may_not_change_more_pages_than_one_reply_may(paired, monkeypatch):
    client, app = paired
    pid, job_id, _ = setup(client, app, monkeypatch)
    provider = app.state.jobs.provider = Splitting(1, first=26)  # 52 pages in the first part.
    await app.state.jobs.run(pid, job_id)
    failed = job_state(client, pid, job_id)
    assert failed["state"] == "failed" and "50 pages" in failed["error"]["message"]
    assert provider.count == 1
