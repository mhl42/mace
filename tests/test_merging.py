"""Merging duplicate pages: retirements in proposals, review, link redirects, and reorganisation."""

import pytest
from test_ingestion import FakeProvider

from mace.errors import MaceError
from mace.jobs import Jobs


def sourced(title, sid, body="", links=""):
    return (
        f"---\ntype: Concept\ntitle: {title}\ndescription: About {title}.\nsources:\n"
        f"- id: {sid}\n  resource: /references/{sid}/v1.md\n  title: {sid}\n---\n\n"
        f"# {title}\n\n{body or title + ' fact.'}[^{sid}]{links}\n\n[^{sid}]: {sid}.\n"
    )


def merged(sids, title="Alpha"):
    labels = "".join(f"[^{s}]" for s in sids)
    defs = "\n".join(f"[^{s}]: {s}." for s in sids)
    return {
        "concept_id": "concepts/alpha",
        "title": title,
        "type": "Concept",
        "description": "Alpha and beta in one page.",
        "tags": [],
        "body": f"# {title}\n\nAlpha fact. Beta fact.{labels}\n\n{defs}",
        "source_ids": sids,
    }


@pytest.fixture
def wiki(store, project):
    store.write_page(project, "concepts/alpha", sourced("Alpha", "src-a"), None, "agent:x", create=True)
    store.write_page(project, "concepts/beta", sourced("Beta", "src-b"), None, "agent:x", create=True)
    store.write_page(
        project,
        "concepts/gamma",
        sourced("Gamma", "src-c", links=" See [Beta](/concepts/beta.md#detail)."),
        None,
        "agent:x",
        create=True,
    )
    for name in ("delta", "epsilon"):
        store.write_page(
            project, f"concepts/{name}", sourced(name.title(), "src-d"), None, "agent:x", create=True
        )
    return project


class MergingProvider(FakeProvider):
    def __init__(self, retired, sids=None):
        super().__init__()
        self.retired, self.sids = retired, sids

    async def select_pages(self, evidence, wiki_map):
        return {"concept_ids": ["concepts/alpha", "concepts/beta"]}, {"total_tokens": 1}

    async def synthesize(self, evidence, context, wiki_map=None):
        sids = self.sids or [evidence[0]["id"], "src-a", "src-b"]
        return {
            "pages": [merged(sids)],
            "retired": self.retired,
            "warnings": [],
            "needs_review": False,
        }, {"total_tokens": 10}


RETIRE_BETA = [{"concept_id": "concepts/beta", "merged_into": "concepts/alpha", "reason": "Same topic."}]


async def test_merge_waits_for_review_then_removes_the_page_and_redirects_links(store, wiki):
    jobs = Jobs(store, MergingProvider(RETIRE_BETA))
    job = jobs.enqueue(wiki, "human:owner", "new.txt", b"Alpha and beta are the same thing.")
    await jobs.run(wiki, job["id"])
    held = jobs.get(wiki, job["id"])
    assert held["state"] == "needs_review"
    assert any("merges and removes pages: concepts/beta into concepts/alpha" in w for w in held["warnings"])
    assert store.read_page(wiki, "concepts/beta")

    review = jobs.review(wiki, job["id"])
    retired = [i for i in review["items"] if i.get("retired")]
    assert [(i["concept_id"], i["merged_into"]) for i in retired] == [("concepts/beta", "concepts/alpha")]
    assert "Beta fact" in retired[0]["before"] and retired[0]["after"] == ""

    revisions = {i["concept_id"]: i["expected_revision"] for i in review["items"]}
    edited = {i["concept_id"]: i["after"] for i in review["items"] if not i.get("retired")}
    done = jobs.resolve(wiki, job["id"], True, revisions, edited)
    assert done["state"] == "completed" and done["retired"] == {"concepts/beta": "concepts/alpha"}
    with pytest.raises(MaceError) as gone:
        store.read_page(wiki, "concepts/beta")
    assert gone.value.code == "PAGE_NOT_FOUND"
    alpha = store.read_page(wiki, "concepts/alpha")
    assert {s["id"] for s in alpha["sources"]} >= {"src-a", "src-b"}
    gamma = store.read_page(wiki, "concepts/gamma")["markdown"]
    assert "[Beta](/concepts/alpha.md#detail)" in gamma
    assert "concepts/beta" not in (store.project_dir(wiki) / "wiki/index.md").read_text()


@pytest.mark.parametrize(
    ("retired", "sids", "message"),
    [
        (
            [{"concept_id": "concepts/delta", "merged_into": "concepts/alpha", "reason": "x"}],
            None,
            "may retire only pages it was given",
        ),
        (
            [{"concept_id": "concepts/beta", "merged_into": "concepts/gamma", "reason": "x"}],
            None,
            "did not write in the same proposal",
        ),
        (
            [{"concept_id": "concepts/alpha", "merged_into": "concepts/alpha", "reason": "x"}],
            None,
            "both kept and retired",
        ),
        (RETIRE_BETA, ["src-a"], "would drop its sources: src-b"),
    ],
)
async def test_unsafe_merges_are_refused(store, wiki, retired, sids, message):
    jobs = Jobs(store, MergingProvider(retired, sids))
    job = jobs.enqueue(wiki, "human:owner", "new.txt", b"Alpha and beta are the same thing.")
    await jobs.run(wiki, job["id"])
    failed = jobs.get(wiki, job["id"])
    assert failed["state"] == "failed", failed
    assert message in failed["error"]["message"]
    assert store.read_page(wiki, "concepts/beta")


@pytest.mark.parametrize(
    ("kept", "owned", "protected"),
    [
        ("concepts/alpha", (), False),
        ("concepts/alpha", ("concepts/alpha",), True),
        ("concepts/alpha", ("concepts/beta",), True),
        ("concepts/topic/alpha", (), False),
        ("concepts/topic/alpha", ("concepts/beta",), True),
    ],
)
async def test_protection_of_the_kept_page_after_an_accepted_merge(store, wiki, kept, owned, protected):
    for cid in owned:
        store.set_protection(wiki, cid, store.read_page(wiki, cid)["revision"], True)

    class Provider(MergingProvider):
        async def synthesize(self, evidence, context, wiki_map=None):
            proposal, usage = await super().synthesize(evidence, context, wiki_map)
            proposal["pages"][0]["concept_id"] = kept
            return proposal, usage

    # The kept page is alpha, or a page under a new ID, and takes the place of the pages merged into
    # it: it is protected when it or one of them was.
    merged_pages = [cid for cid in ("concepts/alpha", "concepts/beta") if cid != kept]
    retire = [{"concept_id": cid, "merged_into": kept, "reason": "Same topic."} for cid in merged_pages]
    jobs = Jobs(store, Provider(retire))
    job = jobs.enqueue(wiki, "human:owner", "new.txt", b"Alpha and beta are the same thing.")
    await jobs.run(wiki, job["id"])
    assert jobs.get(wiki, job["id"])["state"] == "needs_review"
    done = jobs.resolve(wiki, job["id"], True)
    assert done["state"] == "completed" and set(done["retired"]) == set(merged_pages)
    assert store.read_page(wiki, kept)["protected"] is protected


class ReorganisingProvider:
    def __init__(self, clusters):
        self.clusters, self.calls = clusters, []

    async def structured(self, content, instructions, schema):
        self.calls.append(schema.__name__)
        if schema.__name__ == "PageClusters":
            return {"clusters": self.clusters}, {"total_tokens": 3}
        return {
            "pages": [merged(["src-a", "src-b"])],
            "retired": RETIRE_BETA,
            "warnings": [],
            "needs_review": False,
        }, {"total_tokens": 20}


async def test_reorganise_proposes_merges_for_review(store, wiki):
    provider = ReorganisingProvider([["concepts/alpha", "concepts/beta", "concepts/unknown"]])
    jobs = Jobs(store, provider)
    job = jobs.enqueue_reorganise(wiki, "human:owner")
    assert jobs.enqueue_reorganise(wiki, "human:owner")["id"] == job["id"]
    await jobs.run(wiki, job["id"])
    held = jobs.get(wiki, job["id"])
    assert held["state"] == "needs_review", held
    assert provider.calls == ["PageClusters", "Proposal"]
    assert held["usage"]["total_tokens"] == 23
    # The result says what the model saw: every page by title, then the candidates in full.
    assert held["warnings"][0].startswith("Checked ")
    assert "2 looked like possible duplicates" in held["warnings"][0]
    review = jobs.review(wiki, job["id"])
    revisions = {i["concept_id"]: i["expected_revision"] for i in review["items"]}
    jobs.resolve(wiki, job["id"], True, revisions)
    with pytest.raises(MaceError):
        store.read_page(wiki, "concepts/beta")
    assert "/concepts/alpha.md" in store.read_page(wiki, "concepts/gamma")["markdown"]


async def test_reorganise_without_duplicates_completes(store, wiki):
    jobs = Jobs(store, ReorganisingProvider([["concepts/alpha"]]))
    job = jobs.enqueue_reorganise(wiki, "human:owner")
    await jobs.run(wiki, job["id"])
    done = jobs.get(wiki, job["id"])
    assert done["state"] == "completed" and done["warnings"] == [
        "Checked 5 pages by title and summary.",
        "No duplicate pages found.",
    ]


def test_reorganise_endpoint_queues_a_job(client):
    project = client.post("/api/projects", json={"name": "Merge", "description": ""}).json()["id"]
    response = client.post(f"/api/projects/{project}/suggest_merges", json={})
    assert response.status_code == 200, response.text
    job = response.json()
    assert job["kind"] == "suggest_merges" and job["state"] == "queued"
    assert job["title"] == "Merge suggestions"
    # The old name stays for one release and returns the same queued job.
    alias = client.post(f"/api/projects/{project}/reorganise", json={})
    assert alias.status_code == 200 and alias.json()["id"] == job["id"]


async def test_hand_written_citations_count_as_sources(store, project):
    legacy = "src-" + "a" * 24
    page = (
        "---\ntype: Concept\ntitle: Old\nsources:\n"
        f"- resource: {legacy}\n  version: abc\n---\n\n# Old\n\nOld fact.\n"
    )
    store.write_page(project, "concepts/old", page, None, create=True)
    store.write_page(project, "concepts/alpha", sourced("Alpha", "src-a"), None, "agent:x", create=True)
    for name in ("b", "c", "d"):
        store.write_page(project, f"concepts/{name}", sourced(name, "src-d"), None, "agent:x", create=True)

    class Provider(MergingProvider):
        async def select_pages(self, evidence, wiki_map):
            return {"concept_ids": ["concepts/alpha", "concepts/old"]}, {"total_tokens": 1}

    retire = [{"concept_id": "concepts/old", "merged_into": "concepts/alpha", "reason": "Same."}]
    dropped = Jobs(store, Provider(retire, ["src-a"]))
    job = dropped.enqueue(project, "human:owner", "n.txt", b"Old and alpha are one topic.")
    await dropped.run(project, job["id"])
    assert f"would drop its sources: {legacy}" in dropped.get(project, job["id"])["error"]["message"]

    kept = Jobs(store, Provider(retire, ["src-a", legacy]))
    job = kept.enqueue(project, "human:owner", "m.txt", b"Old and alpha are one topic again.")
    await kept.run(project, job["id"])
    assert kept.get(project, job["id"])["state"] == "needs_review"
