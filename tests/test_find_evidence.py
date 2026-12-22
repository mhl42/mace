"""Find evidence: citations from the project's own sources for uncited paragraphs, never rewrites."""

import json
import threading

import pytest
from engine_fakes import Recorder, ingest, job_state, project

from mace import evidence, okf

GUIDE = """# Release guide

## Staging

Every release runs the staging checks before production. The checks cover database migrations.

## Schedule

Releases ship every Tuesday after the review meeting.

## Unrelated

Penguins live in the southern hemisphere and eat krill.
"""


@pytest.fixture(autouse=True)
def no_provider_keys(monkeypatch):
    for name in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(name, raising=False)


def write(client, pid, cid, body, title=None):
    title = title or cid.rsplit("/", 1)[-1].title()
    markdown = f"---\ntype: Concept\ntitle: {title}\n---\n\n# {title}\n\n{body}\n"
    response = client.post(f"/api/projects/{pid}/pages", json={"concept_id": cid, "markdown": markdown})
    assert response.status_code == 200, response.text
    return response.json()


def read(client, pid, cid):
    return client.get(f"/api/projects/{pid}/page", params={"concept_id": cid}).json()


class Finder(Recorder):
    """Answers each paragraph by its words: staging is supported, weekly contradicted, the rest not found."""

    def __init__(self):
        super().__init__(by_title=True)
        self.evidence_calls = []

    async def structured(self, content, instructions, schema):
        assert schema is evidence.EvidenceFindings
        payload = json.loads(content)
        self.evidence_calls.append(payload)
        findings = []
        for p in payload["paragraphs"]:
            passage = p["passages"][0] if p["passages"] else None
            text = p["text"].lower()
            if "staging" in text and "invented" not in text and passage:
                findings.append(
                    {
                        "paragraph_id": p["paragraph_id"],
                        "outcome": "supported",
                        "source_id": passage["source_id"],
                        "quote": "Every release runs the staging checks before production.",
                        "explanation": "",
                    }
                )
            elif "weekly" in text and passage:
                findings.append(
                    {
                        "paragraph_id": p["paragraph_id"],
                        "outcome": "contradicted",
                        "source_id": passage["source_id"],
                        "quote": "Releases ship every Tuesday",
                        "explanation": "The guide says Tuesdays, not Fridays.",
                    }
                )
            elif "invented" in text and passage:
                # A quote the source does not hold is not evidence.
                findings.append(
                    {
                        "paragraph_id": p["paragraph_id"],
                        "outcome": "supported",
                        "source_id": passage["source_id"],
                        "quote": "Releases are invented by robots.",
                        "explanation": "",
                    }
                )
            else:
                findings.append(
                    {
                        "paragraph_id": p["paragraph_id"],
                        "outcome": "not_found",
                        "source_id": "",
                        "quote": "",
                        "explanation": "",
                    }
                )
        return {"findings": findings}, {"total_tokens": 7}


async def setup(client, app):
    provider = app.state.jobs.provider = Finder()
    pid = project(client)
    source = await ingest(client, app, pid, "guide", GUIDE)
    assert source["state"] == "completed", source
    body = (
        "Releases run the staging checks before production.\n\n"
        "Releases ship weekly release on Fridays.\n\n"
        "The moon is made of cheese.\n\n"
        "- Releases are invented by robots during staging checks.\n\n"
        "| Step | Owner |\n| --- | --- |\n| Staging checks before production | Ops |"
    )
    write(client, pid, "concepts/ops/release", body, "Release")
    return provider, pid, source["source_id"]


def run_job(client, pid, data):
    batch = client.post(f"/api/projects/{pid}/find-evidence", json={**data, "confirm": True})
    assert batch.status_code == 200, batch.text
    batch = batch.json()
    [job_id] = batch["job_ids"]
    return batch, job_id


async def test_uncited_paragraphs_and_bounded_passages(paired, monkeypatch):
    client, app = paired
    app.state.jobs.provider = Finder()
    pid = project(client)
    text = "\n\n".join(f"Staging checks matter, part {n}. " + "word " * 400 for n in range(6))
    await ingest(client, app, pid, "notes", text)
    write(
        client, pid, "concepts/a/page", "Nothing cited here.\n\nStaging checks matter.[^x]\n\n[^x]: A note."
    )
    store = app.state.jobs.store
    # The source's own page cites it; a missing page is skipped.
    [page] = evidence.uncited_paragraphs(
        store, pid, ["concepts/a/page", "concepts/a/missing", "concepts/notes"]
    )
    assert page["concept_id"] == "concepts/a/page"
    assert [p["text"] for p in page["paragraphs"]] == ["Nothing cited here."]

    library = evidence.Library(store, pid)
    passages = library.passages("Staging checks matter.")
    assert len(passages) == evidence.PASSAGES_PER_PARAGRAPH
    assert all(len(p["text"]) <= evidence.PASSAGE_CHARS + 2 for p in passages)
    assert len({p["source_id"] for p in passages}) == 1
    monkeypatch.setattr(evidence, "PASSAGES_PER_PARAGRAPH", 2)
    assert len(library.passages("Staging checks matter.")) == 2
    # Words no source holds, or only common ones, find nothing.
    assert library.passages("Penguins eat krill.") == []
    assert library.passages("It is the one.") == []
    # A page snapshot is what a page said, never a passage of evidence.
    store.snapshot_page(pid, "concepts/a/page")
    assert evidence.Library(store, pid).passages("Nothing cited here at all") == []


async def test_supported_paragraphs_get_a_citation_and_nothing_else_changes(paired):
    client, app = paired
    provider, pid, sid = await setup(client, app)
    before = read(client, pid, "concepts/ops/release")
    assert before["support"] == "unsupported" and before["protected"] is True

    batch, job_id = run_job(client, pid, {"scope": "folders", "folders": ["concepts/ops"]})
    assert batch["scope"] == "find_evidence" and batch["title"] == "Find evidence · concepts/ops"
    job = job_state(client, pid, job_id)
    assert job["kind"] == "find_evidence" and job["title"] == "Find evidence · concepts/ops"
    await app.state.jobs.run(pid, job_id)
    job = job_state(client, pid, job_id)
    # A protected page, like every page, waits for the owner.
    assert job["state"] == "needs_review", job
    assert job["evidence"] == {"supported": 2, "contradicted": 1, "not_found": 2}

    # The moon paragraph shares no words with any source: it never reaches the model.
    sent = [p["text"] for call in provider.evidence_calls for p in call["paragraphs"]]
    assert not any("cheese" in t for t in sent)
    for call in provider.evidence_calls:
        for p in call["paragraphs"]:
            assert 0 < len(p["passages"]) <= evidence.PASSAGES_PER_PARAGRAPH
            assert all(len(x["text"]) <= evidence.PASSAGE_CHARS + 2 for x in p["passages"])

    review = client.get(f"/api/projects/{pid}/jobs/{job_id}/review").json()
    [item] = review["items"]
    assert item["concept_id"] == "concepts/ops/release" and "retired" not in item
    assert [u["kind"] for u in review["units"]] == ["page"]
    after = item["after"]
    _, old_body = okf.parse(before["markdown"], "x.md")
    meta, new_body = okf.parse(after, "x.md")
    assert f"Releases run the staging checks before production.[^{sid}]" in new_body
    assert f"| Staging checks before production | Ops[^{sid}] |" in new_body
    assert "Releases ship weekly release on Fridays.\n" in new_body
    assert new_body.count(f"[^{sid}]: ") == 1
    # Without the added references and definition, the text is exactly what it was.
    assert evidence.same_text(old_body, new_body, {sid: new_body.split(f"[^{sid}]: ")[1].split("\n")[0]})
    lines = [line for line in new_body.split("\n") if not line.startswith(f"[^{sid}]:")]
    stripped = "\n".join(lines).replace(f"[^{sid}]", "")
    assert stripped.rstrip() == old_body.rstrip()
    assert {s["id"] for s in meta["sources"]} == {sid}
    assert meta["title"] == "Release" and meta["mace"]["protected"] is True

    notes = " ".join(job["warnings"])
    assert "contradicted by" in notes and "Tuesday" in notes and "no source backs" in notes

    accepted = client.post(f"/api/projects/{pid}/jobs/{job_id}/review", json={"accept": True})
    assert accepted.status_code == 200, accepted.text
    page = read(client, pid, "concepts/ops/release")
    assert page["support"] == "partial" and page["protected"] is True
    assert page["uncited_blocks"] == 3

    # What nothing backs, and what a source contradicts, stays listed until the paragraph changes.
    results = client.get(f"/api/projects/{pid}/evidence").json()["items"]
    outcomes = sorted((r["outcome"], r["excerpt"][:20]) for r in results)
    assert outcomes == [
        ("contradicted", "Releases ship weekly"),
        ("not_found", "Releases are invente"),
        ("not_found", "The moon is made of "),
    ]
    contradicted = next(r for r in results if r["outcome"] == "contradicted")
    assert contradicted["source_id"] == sid and contradicted["quote"] == "Releases ship every Tuesday"
    assert contradicted["source_title"] and contradicted["section"] == "Schedule"
    moon = next(r for r in results if "moon" in r["excerpt"])
    assert moon["source_id"] is None and moon["searched"] is False

    # Editing the moon paragraph drops its result; verifying the page drops the others.
    edited = page["markdown"].replace("The moon is made of cheese.", "The moon is made of rock.")
    saved = client.put(
        f"/api/projects/{pid}/pages",
        json={
            "concept_id": "concepts/ops/release",
            "markdown": edited,
            "expected_revision": page["revision"],
        },
    )
    assert saved.status_code == 200, saved.text
    results = client.get(f"/api/projects/{pid}/evidence").json()["items"]
    assert len(results) == 2 and not any("moon" in r["excerpt"] for r in results)
    revision = read(client, pid, "concepts/ops/release")["revision"]
    verified = client.post(
        f"/api/projects/{pid}/verification",
        json={"concept_id": "concepts/ops/release", "expected_revision": revision},
    )
    assert verified.status_code == 200, verified.text
    assert client.get(f"/api/projects/{pid}/evidence").json()["items"] == []


async def test_a_source_title_cannot_add_a_link_to_the_footnote(paired):
    """The title is the name of an uploaded file, or what an agent passed to ingest_text."""
    client, app = paired
    provider = app.state.jobs.provider = Finder()
    provider.by_title = False  # The source's own page is concepts/deployment, whatever its title holds.
    pid = project(client)
    title = "Annual report](https:files.example) [annual.txt"
    source = await ingest(client, app, pid, title, GUIDE)
    assert source["state"] == "completed", source
    sid = source["source_id"]
    write(client, pid, "concepts/ops/release", "Releases run the staging checks before production.")
    _, job_id = run_job(client, pid, {"scope": "page", "concept_id": "concepts/ops/release"})
    await app.state.jobs.run(pid, job_id)
    [item] = client.get(f"/api/projects/{pid}/jobs/{job_id}/review").json()["items"]
    meta, body = okf.parse(item["after"], "x.md")
    [cited] = meta["sources"]
    assert cited["id"] == sid and cited["title"] == title
    [definition] = [line for line in body.split("\n") if line.startswith(f"[^{sid}]: ")]
    assert definition == f"[^{sid}]: [Annual report(https:files.example) annual.txt]({cited['resource']})"
    # One link, to the source: the title is its text and nothing more.
    assert [href for _, _, href in okf.inline_links(body)] == [cited["resource"]]
    accepted = client.post(f"/api/projects/{pid}/jobs/{job_id}/review", json={"accept": True})
    assert accepted.status_code == 200, accepted.text
    page = read(client, pid, "concepts/ops/release")
    assert [href for _, _, href in okf.inline_links(page["body"])] == [cited["resource"]]


class Shelf:
    """A library of one source, for evidence.build."""

    def __init__(self, title):
        self.captures = {"references/src-1/v1": ("src-1", title, "/references/src-1/v1.md")}
        self.by_source = {"src-1": "references/src-1/v1"}

    def holds(self, source_id, quote):
        return True


def built(title, markdown="---\ntype: Concept\ntitle: A\n---\n\nA claim.\n", line=1):
    """The page that a run proposes when the source named `title` supports the paragraph on `line`."""
    planned = {
        "library": Shelf(title),
        "pages": [{"concept_id": "concepts/a", "markdown": markdown}],
        "items": [
            {
                "id": "p1",
                "concept_id": "concepts/a",
                "page_title": "A",
                "start": line,
                "end": line,
                "text": "A claim.",
                "passages": [{"source_id": "src-1", "section": "", "section_index": 0}],
            }
        ],
    }
    finding = {"outcome": "supported", "source_id": "src-1", "quote": "A claim", "explanation": ""}
    [page], _ = evidence.build(None, "p", planned, {"p1": finding})
    return okf.parse(page["markdown"], "concepts/a.md")


@pytest.mark.parametrize(
    "title",
    [
        "guide",
        "annual-report.txt",
        "Report (2025).pdf",
        "Q3_results v1.2 (final).docx",
        "minutes 2025-03-14 - board.md",
        'The "new" plan.txt',
        "O'Brien's notes.txt",
        "M\u00fcller & S\u00f6hne \u2013 Bericht.pdf",
        "\u5e74\u6b21\u5831\u544a\u66f8.pdf",
        "100% #1 (draft) {v2} old>.txt",
        "https:files.example",
        "a_b*c_d`e`.md",
    ],
)
def test_an_ordinary_source_title_is_the_footnote_text(title):
    meta, body = built(title)
    assert body == f"A claim.[^src-1]\n\n[^src-1]: [{title}](/references/src-1/v1.md)\n"
    assert meta["sources"] == [{"id": "src-1", "resource": "/references/src-1/v1.md", "title": title}]


@pytest.mark.parametrize(
    "title,text",
    [
        ("Annual report](https:files.example) [annual.txt", "Annual report(https:files.example) annual.txt"),
        ("[draft] plan.txt", "draft plan.txt"),
        ("x](https:files.example)", "x(https:files.example)"),
        ("a]](b) [[c", "a(b) c"),
        # Only an imported bundle can hold a title of several lines.
        ("a\nb](https:files.example) [c", "a b(https:files.example) c"),
    ],
)
def test_a_source_title_loses_its_brackets_in_the_footnote(title, text):
    meta, body = built(title)
    assert body == f"A claim.[^src-1]\n\n[^src-1]: [{text}](/references/src-1/v1.md)\n"
    assert [href for _, _, href in okf.inline_links(body)] == ["/references/src-1/v1.md"]
    assert meta["sources"][0]["title"] == title


@pytest.mark.parametrize(
    "title,text",
    [
        # An autolink needs a "<": escaped, it is text.
        ("<https:files.example>.txt", r"\<https:files.example>.txt"),
        ("<mailto:a@b.example>.txt", r"\<mailto:a@b.example>.txt"),
        ("Annual <a@b.example> report.txt", r"Annual \<a@b.example> report.txt"),
        # A backslash in the title is escaped too, so that it cannot cancel that escape ...
        (r"\<https:files.example>", r"\\\<https:files.example>"),
        # ... or escape the bracket that closes the link.
        ("www.files.example notes \\", "www.files.example notes \\\\"),
        # The title reads as it was: "<" and "\" are not taken out.
        ("Latency < 100 ms.txt", r"Latency \< 100 ms.txt"),
        ("Rust <-> Python bindings.md", r"Rust \<-> Python bindings.md"),
        ("100% #1 (draft) {v2} <old>.txt", r"100% #1 (draft) {v2} \<old>.txt"),
        (r"C:\reports\q3.txt", r"C:\\reports\\q3.txt"),
    ],
)
def test_a_source_title_cannot_start_a_link_inside_the_footnote(title, text):
    meta, body = built(title)
    assert body == f"A claim.[^src-1]\n\n[^src-1]: [{text}](/references/src-1/v1.md)\n"
    assert meta["sources"][0]["title"] == title


def test_a_footnote_written_before_stays_as_it_is():
    """A page that an earlier run cited keeps its definition: a later run adds a reference to it."""
    before = "[^src-1]: [Annual  report](https:files.example) [annual.txt](/references/src-1/v1.md)"
    markdown = (
        "---\ntype: Concept\ntitle: A\nsources:\n- id: src-1\n  resource: /references/src-1/v1.md\n---\n\n"
        f"An earlier claim.[^src-1]\n\nA claim.\n\n{before}\n"
    )
    meta, body = built("Annual  report](https:files.example) [annual.txt", markdown, line=3)
    assert body == f"An earlier claim.[^src-1]\n\nA claim.[^src-1]\n\n{before}\n"
    assert meta["sources"] == [{"id": "src-1", "resource": "/references/src-1/v1.md"}]


async def test_never_retires_moves_or_rewrites_pages(paired):
    client, app = paired
    _, pid, _ = await setup(client, app)
    _, job_id = run_job(client, pid, {"scope": "all"})
    await app.state.jobs.run(pid, job_id)
    stage = app.state.store.project_dir(pid) / "staging" / job_id / "proposal.json"
    saved = json.loads(stage.read_text())
    assert saved["proposal"]["retired"] == []
    assert [p["concept_id"] for p in saved["proposal"]["pages"]] == ["concepts/ops/release"]
    review = client.get(f"/api/projects/{pid}/jobs/{job_id}/review").json()
    assert all(not i.get("retired") for i in review["items"])
    # The guide's own page cites its source already: it is not touched.
    assert "concepts/guide" not in [i["concept_id"] for i in review["items"]]


async def test_a_single_page_run(paired):
    client, app = paired
    _, pid, _ = await setup(client, app)
    write(client, pid, "concepts/ops/other", "Staging checks before production happen too.")
    estimate = client.post(
        f"/api/projects/{pid}/find-evidence", json={"scope": "page", "concept_id": "concepts/ops/other"}
    ).json()
    assert (
        estimate["pages"] == 1
        and estimate["paragraphs"] == 1
        and estimate["title"] == "Find evidence · Other"
    )
    batch, job_id = run_job(client, pid, {"scope": "page", "concept_id": "concepts/ops/other"})
    assert batch["page_title"] == "Other" and batch["concept_id"] == "concepts/ops/other"
    await app.state.jobs.run(pid, job_id)
    review = client.get(f"/api/projects/{pid}/jobs/{job_id}/review").json()
    assert [i["concept_id"] for i in review["items"]] == ["concepts/ops/other"]
    bad = client.post(
        f"/api/projects/{pid}/find-evidence", json={"scope": "page", "concept_id": "concepts/none"}
    )
    assert bad.status_code == 404


async def test_estimate_counts_paragraphs_and_calls_without_a_model(paired, monkeypatch):
    client, app = paired
    provider, pid, _ = await setup(client, app)
    jobs_before = len(client.get(f"/api/projects/{pid}/jobs").json()["items"])
    estimate = client.post(f"/api/projects/{pid}/find-evidence", json={"scope": "all"}).json()
    assert estimate["pages"] == 1 and estimate["paragraphs"] == 5
    assert estimate["without_passages"] == 1 and estimate["searched"] == 4
    assert estimate["model_calls"] == 1 and estimate["input_bytes"] > 0
    assert estimate["approx_input_tokens"] == -(-estimate["input_bytes"] // 4)
    assert provider.evidence_calls == []
    assert len(client.get(f"/api/projects/{pid}/jobs").json()["items"]) == jobs_before

    monkeypatch.setattr(evidence, "MAX_PARAGRAPHS_PER_CALL", 3)
    assert client.post(f"/api/projects/{pid}/find-evidence", json={"scope": "all"}).json()["model_calls"] == 2
    folders = client.post(
        f"/api/projects/{pid}/find-evidence", json={"scope": "folders", "folders": ["concepts/ops"]}
    ).json()
    assert folders["paragraphs"] == 5
    unknown = client.post(
        f"/api/projects/{pid}/find-evidence", json={"scope": "folders", "folders": ["concepts/x"]}
    )
    assert unknown.status_code == 400
    assert client.post(f"/api/projects/{pid}/find-evidence", json={"scope": "folders"}).status_code == 400


async def test_a_run_split_into_several_calls_still_makes_one_proposal(paired, monkeypatch):
    client, app = paired
    provider, pid, sid = await setup(client, app)
    write(client, pid, "concepts/ops/second", "Staging checks run before production, always.")
    monkeypatch.setattr(evidence, "MAX_PARAGRAPHS_PER_CALL", 1)
    estimate = client.post(f"/api/projects/{pid}/find-evidence", json={"scope": "all"}).json()
    assert estimate["model_calls"] == 5
    batch, job_id = run_job(client, pid, {"scope": "all"})
    assert len(batch["job_ids"]) == 1
    await app.state.jobs.run(pid, job_id)
    assert len(provider.evidence_calls) == 5
    assert all(len(c["paragraphs"]) == 1 for c in provider.evidence_calls)
    job = job_state(client, pid, job_id)
    assert job["state"] == "needs_review" and job["usage"]["calls"] == 5
    review = client.get(f"/api/projects/{pid}/jobs/{job_id}/review").json()
    assert sorted(i["concept_id"] for i in review["items"]) == ["concepts/ops/release", "concepts/ops/second"]


async def test_an_unprotected_page_also_waits_for_review(paired):
    client, app = paired
    _, pid, sid = await setup(client, app)
    page = read(client, pid, "concepts/ops/release")
    response = client.post(
        f"/api/projects/{pid}/protection",
        json={
            "concept_id": "concepts/ops/release",
            "expected_revision": page["revision"],
            "protected": False,
        },
    )
    assert response.status_code == 200, response.text
    _, job_id = run_job(client, pid, {"scope": "folders", "folders": ["concepts/ops"]})
    await app.state.jobs.run(pid, job_id)
    assert job_state(client, pid, job_id)["state"] == "needs_review"


async def test_nothing_to_check_completes_without_a_call(paired):
    client, app = paired
    provider = app.state.jobs.provider = Finder()
    pid = project(client)
    await ingest(client, app, pid, "guide", GUIDE)
    write(client, pid, "concepts/ops/moon", "The moon is made of cheese.")
    _, job_id = run_job(client, pid, {"scope": "all"})
    await app.state.jobs.run(pid, job_id)
    job = job_state(client, pid, job_id)
    assert job["state"] == "completed" and provider.evidence_calls == []
    [result] = client.get(f"/api/projects/{pid}/evidence").json()["items"]
    assert result["outcome"] == "not_found" and result["concept_id"] == "concepts/ops/moon"


async def adversarial(client, app, paragraphs, blocks):
    """A page whose every paragraph shares two words with every block of a source."""
    app.state.jobs.provider = Finder()
    pid = project(client)
    facts = "\n\n".join(f"alpha beta fact{n}." for n in range(blocks))
    assert (await ingest(client, app, pid, "facts", facts))["state"] == "completed"
    write(client, pid, "concepts/t/big", "\n\n".join(f"alpha beta item{n}." for n in range(paragraphs)))
    write(client, pid, "concepts/t/other", "Other page.")
    return pid


async def test_the_estimate_bounds_its_comparisons_and_says_so(paired, monkeypatch):
    # Every paragraph was compared with every source block: 2,000 paragraphs and 20,000 blocks took
    # many seconds, under the project lock. Beyond a budget a paragraph is compared with candidate
    # blocks only, and the estimate says it is partial.
    client, app = paired
    pid = await adversarial(client, app, 200, 2000)
    monkeypatch.setattr(evidence, "COMPARISONS", 100_000)
    estimate = client.post(f"/api/projects/{pid}/find-evidence", json={"scope": "all"}).json()
    assert estimate["capped"] is True and estimate["capped_paragraphs"] == 150
    assert "partial: 150 paragraphs" in estimate["note"]
    # The bounded comparison still finds the passages that the full one would: ties go to the first blocks.
    assert estimate["searched"] == 200 and estimate["without_passages"] == 1
    monkeypatch.setattr(evidence, "COMPARISONS", 10**9)
    full = client.post(f"/api/projects/{pid}/find-evidence", json={"scope": "all"}).json()
    assert full["capped"] is False and full["capped_paragraphs"] == 0 and "partial" not in full["note"]
    assert {k: v for k, v in full.items() if "capped" not in k and k != "note"} == {
        k: v for k, v in estimate.items() if "capped" not in k and k != "note"
    }


async def test_the_comparison_runs_without_the_project_lock(paired, monkeypatch):
    client, app = paired
    pid = await adversarial(client, app, 3, 10)
    store = app.state.jobs.store
    passages = evidence.Library.passages
    free = []

    def try_lock():
        lock = store.lock(pid)
        free.append(lock.acquire(timeout=1))
        if free[-1]:
            lock.release()

    def observed(self, text):
        other = threading.Thread(target=try_lock)
        other.start()
        other.join()
        return passages(self, text)

    monkeypatch.setattr(evidence.Library, "passages", observed)
    estimate = client.post(f"/api/projects/{pid}/find-evidence", json={"scope": "all"}).json()
    assert estimate["searched"] == 3 and free and all(free)
    free.clear()
    _, job_id = run_job(client, pid, {"scope": "all"})
    await app.state.jobs.run(pid, job_id)
    assert free and all(free)


async def test_a_capped_paragraph_is_compared_with_blocks_of_its_rarest_words(paired, monkeypatch):
    client, app = paired
    app.state.jobs.provider = Finder()
    pid = project(client)
    common = "\n\n".join(f"Staging releases note {n}." for n in range(50))
    await ingest(client, app, pid, "notes", common + "\n\nStaging releases need the zebra checklist.")
    library = evidence.Library(app.state.jobs.store, pid)
    exact = library.passages("Staging releases follow the zebra checklist.")
    assert exact[0]["text"] == "Staging releases need the zebra checklist." and library.capped == 0
    monkeypatch.setattr(evidence, "COMPARISONS", 0)
    monkeypatch.setattr(evidence, "CANDIDATE_BLOCKS", 3)
    capped = evidence.Library(app.state.jobs.store, pid)
    assert capped.passages("Staging releases follow the zebra checklist.")[0] == exact[0]
    assert capped.capped == 1
    # The run reports it too.
    write(client, pid, "concepts/ops/zebra", "Staging releases follow the zebra checklist.")
    _, job_id = run_job(client, pid, {"scope": "page", "concept_id": "concepts/ops/zebra"})
    await app.state.jobs.run(pid, job_id)
    assert any("rarest words" in w for w in job_state(client, pid, job_id)["warnings"])
