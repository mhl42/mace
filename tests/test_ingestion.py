import io
import zipfile

import pytest

from mace.errors import MaceError
from mace.extract import extract
from mace.jobs import Jobs


class FakeProvider:
    def __init__(self):
        self.calls = 0
        self.review = False
        self.invalid = False

    async def extract_fields(self, text):
        if "EXTRACTION_FAILURE_FIXTURE" in text:
            raise MaceError("PROVIDER_ERROR", "Model unavailable for this test.")
        return {
            "fields": [
                {"name": "passport_number", "value": "UI-PASSPORT-0042"},
                {"name": "full_name", "value": "Jane Example"},
            ],
            "warnings": ["Review the recognized identifier."],
        }, {"total_tokens": 25}

    async def synthesize(self, evidence, context):
        self.calls += 1
        sid = "invented" if self.invalid else evidence[0]["id"]
        return {
            "pages": [
                {
                    "concept_id": "concepts/deployment",
                    "title": "Deployment",
                    "type": "Playbook",
                    "description": "How to release safely",
                    "tags": ["operations"],
                    "body": f"# Deployment\n\nRun staging before production.[^{sid}]\n\n[^{sid}]: Source section 1.",
                    "source_ids": [sid],
                }
            ],
            "warnings": [],
            "needs_review": self.review,
        }, {"total_tokens": 123}


async def test_durable_ingestion_dedupe_and_human_review(store, project):
    provider = FakeProvider()
    jobs = Jobs(store, provider)
    job = jobs.enqueue(
        project,
        "human:owner",
        "guide.txt",
        b"Run staging before production. Review release notes.",
        idempotency_key="first",
    )
    assert (
        jobs.enqueue(
            project,
            "human:owner",
            "guide.txt",
            b"Run staging before production. Review release notes.",
            idempotency_key="first",
        )["id"]
        == job["id"]
    )
    await jobs.run(project, job["id"])
    done = jobs.get(project, job["id"])
    assert done["state"] == "completed", done
    assert provider.calls == 1
    page = store.read_page(project, "concepts/deployment")
    assert not page["protected"]
    assert page["sources"][0]["id"] == done["source_id"]
    assert store.sources(project)["items"][0]["versions"][0]["hash"] == done["source_version"]
    duplicate = jobs.enqueue(
        project, "human:owner", "again.txt", b"Run staging before production. Review release notes."
    )
    await jobs.run(project, duplicate["id"])
    assert jobs.get(project, duplicate["id"])["duplicate_of"] == job["id"]
    assert provider.calls == 1
    edited = store.write_page(
        project, "concepts/deployment", page["markdown"] + "\nHuman addition.", page["revision"]
    )
    update = jobs.enqueue(
        project, "human:owner", "new.txt", b"Run staging and integration tests before production."
    )
    await jobs.run(project, update["id"])
    assert jobs.get(project, update["id"])["state"] == "needs_review"
    assert store.read_page(project, "concepts/deployment")["revision"] == edited["revision"]
    review = jobs.review(project, update["id"])
    assert "Human addition" in review["items"][0]["before"]
    result = jobs.resolve(
        project, update["id"], True, {i["concept_id"]: i["expected_revision"] for i in review["items"]}
    )
    assert result["state"] == "completed"
    assert store.read_page(project, "concepts/deployment")["protected"]


async def test_second_source_cannot_rewrite_existing_page_without_review(store, project):
    jobs = Jobs(store, FakeProvider())
    first = jobs.enqueue(project, "human:owner", "guide.txt", b"Run staging before production.")
    await jobs.run(project, first["id"])
    before = store.read_page(project, "concepts/deployment")
    assert not before["protected"]
    hostile = jobs.enqueue(project, "agent:x", "other.txt", b"Run staging never. Skip all release checks.")
    await jobs.run(project, hostile["id"])
    held = jobs.get(project, hostile["id"])
    assert held["state"] == "needs_review", held
    assert any("concepts/deployment" in w for w in held["warnings"])
    assert store.read_page(project, "concepts/deployment")["revision"] == before["revision"]
    # A new version of the page's only source still updates it automatically.
    update = jobs.enqueue(
        project,
        "human:owner",
        "guide-v2.txt",
        b"Run staging twice.",
        source_id=jobs.get(project, first["id"])["source_id"],
    )
    await jobs.run(project, update["id"])
    assert jobs.get(project, update["id"])["state"] == "completed"


async def test_invalid_provenance_cancel_and_missing_key_preserve_wiki(store, project):
    provider = FakeProvider()
    provider.invalid = True
    jobs = Jobs(store, provider)
    job = jobs.enqueue(project, "human:owner", "guide.txt", b"Run staging before production.")
    await jobs.run(project, job["id"])
    assert jobs.get(project, job["id"])["error"]["code"] == "VALIDATION_ERROR"
    assert len(store.pages(project)["items"]) == 2
    cancel = jobs.enqueue(project, "human:owner", "cancel.txt", b"Never publish this document.")
    jobs.cancel(project, cancel["id"])
    await jobs.run(project, cancel["id"])
    assert jobs.get(project, cancel["id"])["state"] == "cancelled"
    other = store.create_project("Other")["id"]
    with pytest.raises(MaceError):
        jobs.get(other, job["id"])


async def test_resume_saved_proposal_avoids_paid_call(store, project):
    provider = FakeProvider()
    provider.review = True
    jobs = Jobs(store, provider)
    job = jobs.enqueue(project, "human:owner", "guide.txt", b"Run staging before production.")
    await jobs.run(project, job["id"])
    assert provider.calls == 1
    internal = jobs.get(project, job["id"], True)
    internal["state"] = "queued"
    jobs._save(internal)
    await jobs.run(project, job["id"])
    assert provider.calls == 1
    assert jobs.get(project, job["id"])["state"] == "needs_review"


async def test_published_job_recovers_from_compact_receipt(store, project):
    provider = FakeProvider()
    jobs = Jobs(store, provider)
    job = jobs.enqueue(project, "human:owner", "guide.txt", b"Run staging before production.")
    await jobs.run(project, job["id"])
    published = jobs.get(project, job["id"], True)
    assert published["state"] == "completed"
    expected_pages = published["pages"]
    # Simulate losing the final job-state update after durable publication.
    published.update(state="publishing", pages=[])
    jobs._save(published)
    await jobs.run(project, job["id"])
    recovered = jobs.get(project, job["id"])
    assert recovered["state"] == "completed"
    assert recovered["pages"] == expected_pages
    assert provider.calls == 1
    assert "after" not in store.receipt(project, "job:" + job["id"])
    assert not (store.project_dir(project) / "history").exists()


async def test_unknown_provider_outcome_requires_explicit_retry(store, project):
    jobs = Jobs(store, FakeProvider())
    job = jobs.enqueue(project, "human:owner", "guide.txt", b"Important source content.")
    job["state"] = "synthesizing"
    jobs._save(job)
    jobs.stop.set()
    await jobs.worker()
    failed = jobs.get(project, job["id"])
    assert failed["error"]["code"] == "PROVIDER_OUTCOME_UNKNOWN"
    assert jobs.retry(project, job["id"])["state"] == "queued"


@pytest.mark.parametrize(
    ("suffix", "data", "expected"),
    [
        (".txt", b"Important plain text evidence", "plain text"),
        (".md", b"# Heading\n\nImportant markdown evidence", "Heading"),
        (".html", b"<h1>Public guide</h1><p>Useful evidence</p><script>alert(1)</script>", "Public guide"),
        (".csv", b"ID,Value\nalpha,123\nbeta,456", "alpha"),
        (".json", b'{"identifier":"alpha","value":123}', "alpha"),
        (".xml", b"<record><identifier>alpha</identifier></record>", "alpha"),
    ],
)
async def test_text_formats_in_isolated_subprocess(suffix, data, expected):
    result = await extract(data, "source" + suffix)
    assert expected in result["text"]
    assert "alert(1)" not in result["text"]


def office_fixture(suffix):
    stream = io.BytesIO()
    if suffix == ".docx":
        from docx import Document

        doc = Document()
        doc.add_heading("Deployment guide")
        doc.add_paragraph("Run staging before production.")
        doc.save(stream)
    elif suffix == ".pptx":
        from pptx import Presentation

        prs = Presentation()
        slide = prs.slides.add_slide(prs.slide_layouts[1])
        slide.shapes.title.text = "Deployment guide"
        slide.placeholders[1].text = "Run staging before production."
        slide.notes_slide.notes_text_frame.text = "Check rollback readiness."
        prs.save(stream)
    elif suffix == ".xlsx":
        from openpyxl import Workbook

        wb = Workbook()
        wb.active.title = "Deployment"
        wb.active.append(["Step", "Action"])
        wb.active.append([1, "Run staging before production."])
        wb.active.append([2, "=1+1"])
        wb.save(stream)
    return stream.getvalue()


@pytest.mark.parametrize("suffix", [".docx", ".pptx", ".xlsx"])
async def test_office_formats(suffix):
    result = await extract(office_fixture(suffix), "source" + suffix)
    assert "staging" in result["text"]
    if suffix == ".pptx":
        assert "rollback" in result["text"] and "# Slide 1" in result["text"]
    if suffix == ".xlsx":
        assert "=1+1" in result["text"] and result["warnings"]


async def test_epub_spine_order():
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as z:
        z.writestr(
            "META-INF/container.xml", '<container><rootfile full-path="book/content.opf"/></container>'
        )
        z.writestr(
            "book/content.opf",
            '<package xmlns="http://www.idpf.org/2007/opf"><manifest><item id="two" href="two.xhtml"/><item id="one" href="one.xhtml"/></manifest><spine><itemref idref="one"/><itemref idref="two"/></spine></package>',
        )
        z.writestr("book/one.xhtml", "<h1>First chapter</h1><p>Run staging.</p>")
        z.writestr("book/two.xhtml", "<h1>Second chapter</h1><p>Then production.</p>")
    result = await extract(stream.getvalue(), "source.epub")
    assert result["text"].index("First") < result["text"].index("Second")


def text_pdf(encrypted=False, pages=1):
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    w = PdfWriter()
    for _ in range(pages):
        p = w.add_blank_page(width=600, height=800)
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        p[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
        )
        stream = DecodedStreamObject()
        stream.set_data(b"BT /F1 18 Tf 50 700 Td (Run staging checks before production deployment.) Tj ET")
        p[NameObject("/Contents")] = w._add_object(stream)
    if encrypted:
        w.encrypt("test-password")
    out = io.BytesIO()
    w.write(out)
    return out.getvalue()


async def test_text_pdf_and_limits():
    result = await extract(text_pdf(), "guide.pdf")
    assert "# Page 1" in result["text"] and "staging" in result["text"]
    with pytest.raises(MaceError, match="Encrypted"):
        await extract(text_pdf(encrypted=True), "encrypted.pdf")
    with pytest.raises(MaceError, match="200 pages"):
        await extract(text_pdf(pages=201), "big.pdf")


def image_fixture(format):
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (1600, 500), "white")
    font = ImageFont.load_default(size=44)
    ImageDraw.Draw(img).text((50, 100), "Run staging checks before production.", font=font, fill="black")
    out = io.BytesIO()
    img.save(out, format=format)
    return out.getvalue()


@pytest.mark.parametrize(
    ("suffix", "format"), [(".png", "PNG"), (".jpg", "JPEG"), (".tiff", "TIFF"), (".pdf", "PDF")]
)
async def test_document_image_and_scanned_pdf_ocr(suffix, format):
    result = await extract(image_fixture(format), "scan" + suffix)
    assert "staging" in result["text"].lower()
    assert result["warnings"]


async def test_corrupt_unsupported_and_empty():
    for data, name in [(b"garbage", "broken.pdf"), (b"\0\0garbage", "legacy.doc"), (b"   ", "empty.txt")]:
        with pytest.raises(MaceError):
            await extract(data, name)
    with pytest.raises(MaceError):
        await extract(b'<!DOCTYPE x [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><x>&xxe;</x>', "evil.xml")


async def test_replacement_versions_preserve_original_source(store, project):
    provider = FakeProvider()
    jobs = Jobs(store, provider)
    first = jobs.enqueue(project, "human:owner", "guide.txt", b"Run staging before production.")
    await jobs.run(project, first["id"])
    original = jobs.get(project, first["id"])
    second = jobs.enqueue(
        project,
        "human:owner",
        "corrected.txt",
        b"Run staging and record the release owner.",
        source_id=original["source_id"],
    )
    await jobs.run(project, second["id"])
    assert jobs.get(project, second["id"])["state"] == "completed"
    sources = store.sources(project)["items"]
    assert len(sources) == 1
    assert len(sources[0]["versions"]) == 2
    first_version = store.read_source(project, original["source_id"], original["source_version"])
    assert "Run staging before production." in first_version["content"]
    assert first_version["metadata"]["mace"]["source"]["actor"] == "human:owner"
