import base64
import io
import json
import random
import shutil
import subprocess
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from test_ingestion import image_fixture, text_pdf

from mace.api import create_app
from mace.auth import Credentials
from mace.errors import MaceError
from mace.extract import convert, extract
from mace.provider import DocumentFields, OpenAIProvider
from mace.vault_fields import FieldExtractor


class FieldProvider:
    def __init__(self):
        self.texts = []
        self.failure = None
        self.proposal = {
            "fields": [{"name": "passport_number", "value": "007321"}],
            "warnings": ["Check against the original."],
        }

    async def extract_fields(self, text):
        self.texts.append(text)
        if self.failure:
            raise self.failure
        return self.proposal, {"total_tokens": 25}


@pytest.fixture
def field_client(tmp_path):
    provider = FieldProvider()
    app = create_app(tmp_path / "fields", start_workers=False, provider=provider)
    with TestClient(app, base_url="http://127.0.0.1:7820") as client:
        client.headers["Origin"] = "http://127.0.0.1:7820"
        paired = client.post("/api/pair", json={"code": app.state.credentials.pairing_code})
        client.headers["X-Mace-CSRF"] = paired.json()["csrf"]
        yield client, provider


def test_pdf_field_extraction_is_transient_and_separate_from_knowledge(field_client):
    client, provider = field_client
    response = client.post(
        "/api/vault/extract-fields",
        json={"filename": "passport.pdf", "data_base64": base64.b64encode(text_pdf()).decode()},
    )
    assert response.status_code == 200, response.text
    assert response.json()["fields"] == {"passport_number": "007321"}
    assert response.json()["warnings"] == ["Check against the original."]
    assert "staging" in provider.texts[0]
    assert client.get("/api/projects").json()["items"] == []
    assert client.get("/api/vaults").json()["items"] == []
    with client.app.state.store.sql() as db:
        assert db.execute("SELECT count(*) FROM jobs").fetchone()[0] == 0
    for path in client.app.state.store.root.rglob("*"):
        if path.is_file():
            assert b"007321" not in path.read_bytes()
            assert b"staging" not in path.read_bytes()
    body = {"filename": "passport.pdf", "data_base64": base64.b64encode(text_pdf()).decode()}
    assert (
        client.post("/api/vault/extract-fields", json=body, headers={"X-Mace-CSRF": "wrong"}).status_code
        == 403
    )
    assert (
        client.post(
            "/api/vault/extract-fields", json=body, headers={"Origin": "https://evil.example"}
        ).status_code
        == 403
    )


def test_ocr_import_uses_existing_converter_and_reports_missing_dependency(field_client):
    client, provider = field_client
    response = client.post(
        "/api/vault/extract-fields",
        json={"filename": "scan.png", "data_base64": base64.b64encode(image_fixture("PNG")).decode()},
    )
    if shutil.which("tesseract"):
        assert response.status_code == 200, response.text
        assert "staging" in provider.texts[0].lower()
        assert response.json()["warnings"]
    else:
        assert response.json()["error"]["code"] == "EXTRACTION_UNAVAILABLE"
        assert provider.texts == []


def test_extraction_and_model_errors_allow_manual_import_without_echoing_documents(field_client):
    client, provider = field_client
    assert (
        client.post(
            "/api/vault/extract-fields", json={"filename": "x.txt", "data_base64": "not base64"}
        ).status_code
        == 400
    )
    body = {"filename": "x.txt", "data_base64": base64.b64encode(b"CONFIDENTIAL-FIELD-DOCUMENT").decode()}
    provider.failure = MaceError("PROVIDER_ERROR", "Model refused or returned incomplete output.")
    response = client.post("/api/vault/extract-fields", json=body)
    assert response.json()["error"]["code"] == "PROVIDER_ERROR"
    assert "CONFIDENTIAL-FIELD-DOCUMENT" not in response.text
    provider.failure = None
    provider.proposal = {
        "fields": [{"name": "name", "value": "one"}, {"name": "name", "value": "two"}],
        "warnings": [],
    }
    assert client.post("/api/vault/extract-fields", json=body).json()["error"]["code"] == "PROVIDER_ERROR"
    provider.proposal = {"fields": [{"name": [], "value": "bad"}], "warnings": []}
    assert client.post("/api/vault/extract-fields", json=body).json()["error"]["code"] == "PROVIDER_ERROR"


async def test_field_extraction_bounds_concurrency_and_releases_slot():
    extractor = FieldExtractor(FieldProvider())
    extractor.active = 2
    with pytest.raises(MaceError) as busy:
        await extractor.run("x.txt", base64.b64encode(b"sample text").decode())
    assert busy.value.code == "CAPACITY_EXCEEDED"
    extractor.active = 0
    with pytest.raises(MaceError):
        await extractor.run("x.exe", base64.b64encode(b"sample text").decode())
    assert extractor.active == 0


async def test_field_provider_uses_selected_model_schema_and_no_response_storage(store, monkeypatch):
    import mace.provider as module

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    credentials = Credentials(store)
    credentials.save_settings(api_key="sk-fake-test-key", model="selected-model")
    observed = {}

    class Client:
        def __init__(self, **kwargs):
            self.responses = self

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def parse(self, **kwargs):
            observed.update(kwargs)
            return SimpleNamespace(
                status="completed",
                output_parsed=DocumentFields(
                    fields=[{"name": "passport_number", "value": "00123"}], warnings=[]
                ),
                usage=None,
            )

    monkeypatch.setattr(module, "AsyncOpenAI", Client)
    result, _ = await OpenAIProvider(credentials).extract_fields("Passport number: 00123")
    assert result["fields"][0]["value"] == "00123"
    assert observed["model"] == "selected-model"
    assert observed["text_format"] is DocumentFields
    assert observed["store"] is False
    assert "tools" not in observed
    assert "UNTRUSTED DATA" in observed["input"][0]["content"]
    assert "Passport number" in json.loads(observed["input"][1]["content"])["document_text"]


@pytest.mark.parametrize("suffix,format", [(".png", "PNG"), (".pdf", "PDF")])
def test_empty_ocr_does_not_become_page_heading_evidence(monkeypatch, suffix, format):
    monkeypatch.setattr("mace.extract.ocr", lambda image, warnings: "")
    with pytest.raises(MaceError) as failure:
        convert(image_fixture(format), suffix)
    assert failure.value.code == "EXTRACTION_EMPTY"


def test_model_without_fields_reports_empty_result_instead_of_success(field_client):
    client, provider = field_client
    provider.proposal = {"fields": [], "warnings": []}
    response = client.post(
        "/api/vault/extract-fields",
        json={"filename": "passport.pdf", "data_base64": base64.b64encode(text_pdf()).decode()},
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "FIELDS_NOT_FOUND"


def test_ocr_language_failure_is_actionable_and_does_not_echo_document_details(monkeypatch):
    monkeypatch.setattr("mace.extract.shutil.which", lambda name: "/fake/tesseract")

    def failed(*args, **kwargs):
        raise subprocess.CalledProcessError(
            1,
            ["tesseract"],
            stderr=b"Error opening data file /private/CONFIDENTIAL/eng.traineddata\nFailed loading language 'eng'\nTesseract couldn't load any languages!",
        )

    monkeypatch.setattr("mace.extract.subprocess.run", failed)
    with pytest.raises(MaceError) as failure:
        convert(image_fixture("PNG"), ".png")
    assert failure.value.code == "EXTRACTION_UNAVAILABLE"
    assert "language data" in failure.value.message
    assert "CONFIDENTIAL" not in json.dumps(failure.value.result())


async def test_ocr_accepts_valid_images_larger_than_converter_temporary_file_limit(tmp_path, monkeypatch):
    from PIL import Image

    binary = tmp_path / "tesseract"
    binary.write_text("#!/bin/sh\ncat >/dev/null\nprintf 'conf\\ttext\\n95\\tSynthetic OCR evidence\\n'\n")
    binary.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path) + ":/usr/bin:/bin")
    image = Image.frombytes("RGB", (1800, 1800), random.Random(0).randbytes(1800 * 1800 * 3))
    data = io.BytesIO()
    image.save(data, format="PNG")
    assert 8 * 1024**2 < len(data.getvalue()) < 20 * 1024**2
    result = await extract(data.getvalue(), "scan.png", confidential=True)
    assert "Synthetic OCR evidence" in result["text"]
