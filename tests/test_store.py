import io
import threading
import zipfile
from concurrent.futures import ThreadPoolExecutor

import pytest

from mace import okf
from mace.archives import export_project, import_project
from mace.errors import MaceError
from mace.store import Store
from mace.util import token_count


def test_revision_conflict_without_history(store, project, markdown):
    p = store.write_page(project, "concepts/launch", markdown, None, create=True)
    barrier = threading.Barrier(2)

    def write(word):
        barrier.wait()
        try:
            return store.write_page(project, "concepts/launch", markdown + word, p["revision"])
        except MaceError as e:
            return e.code

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(write, ["First", "Second"]))
    assert results.count("REVISION_CONFLICT") == 1
    latest = store.read_page(project, "concepts/launch")
    assert "custom_field: preserved" in latest["markdown"]
    assert latest["protected"]
    assert latest["revision"] != p["revision"]
    assert not (store.project_dir(project) / "history").exists()
    assert not list((store.project_dir(project) / "journal").iterdir())


def test_isolation_archive_and_idempotency(store, project, markdown):
    other = store.create_project("Other")["id"]
    a = store.write_page(project, "concepts/launch", markdown, None, create=True, key="a")
    assert (
        store.write_page(project, "concepts/launch", markdown, None, create=True, key="a")["revision"]
        == a["revision"]
    )
    assert store.search(other, "staging")["items"] == []
    with pytest.raises(MaceError, match="Page not found"):
        store.read_page(other, "concepts/launch")
    store.update_project(project, name="Renamed", archived=True)
    assert store.project(project)["name"] == "Renamed"
    with pytest.raises(MaceError, match="read-only"):
        store.write_page(project, "concepts/no", markdown, None, create=True)
    store.update_project(project, archived=False)
    assert store.project(project)["id"] == project


def test_external_edits_preserved_and_invalid_omitted(store, project, markdown):
    p = store.write_page(project, "concepts/launch", markdown, None, create=True)
    file = store.project_dir(project) / "wiki/concepts/launch.md"
    file.write_text(markdown + "\nExternal change.")
    with pytest.raises(MaceError) as e:
        store.write_page(project, "concepts/launch", markdown + "overwrite", p["revision"])
    assert e.value.code == "REVISION_CONFLICT"
    assert "External change" in file.read_text()
    assert not (store.project_dir(project) / "history").exists()
    file.write_text("---\ntype: [invalid]\n---\nBroken")
    result = store.rescan(project)
    assert result["items"][0]["id"] == "concepts/launch"
    assert "invalid" in file.read_text()
    assert store.search(project, "Broken")["items"] == []
    with pytest.raises(MaceError):
        export_project(store, project)


def test_protected_automatic_change(store, project, markdown):
    p = store.write_page(project, "concepts/launch", markdown, None, create=True)
    with pytest.raises(MaceError, match="requires review"):
        store.publish(
            project,
            {"concepts/launch": markdown + "Auto"},
            {"concepts/launch": p["revision"]},
            "mace",
            "ingest",
            automatic=True,
        )
    assert store.read_page(project, "concepts/launch")["revision"] == p["revision"]


@pytest.mark.parametrize(
    "cid",
    ["../escape", "/tmp/escape", "concepts/../../bad", "concepts\\bad", "concepts//bad", "concepts/a.md"],
)
def test_path_rejection(store, project, markdown, cid):
    with pytest.raises(MaceError):
        store.write_page(project, cid, markdown, None, create=True)


def test_symlink_rejection(store, project, markdown, tmp_path):
    (store.project_dir(project) / "wiki/evil").symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(MaceError):
        store.write_page(project, "evil/escape", markdown, None, create=True)


def test_format_compatibility_and_verification():
    meta, body = okf.parse(
        '---\ntype: Unknown type\ntimestamp: 2025-01-01T00:00:00Z\nverified: {by: "human:alice", at: "2025-01-01T00:00:00Z"}\ncustom: {value: 7}\n---\nText',
        "concept.md",
    )
    assert meta["custom"] == {"value": 7}
    assert okf.parse(okf.render(meta, body), "concept.md")[0] == meta
    assert "asserted provenance" in okf.warnings(meta)[0]
    with pytest.raises(MaceError):
        okf.parse("---\ntype: &a [*a]\n---\nBad", "bad.md")
    with pytest.raises(MaceError):
        okf.parse("---\ntype: Concept\n---\nIndex", "concepts/index.md")


def test_move_updates_relative_links_sources_and_backlinks(store, project, markdown):
    page = store.write_page(
        project, "concepts/launch", markdown + "\n[Neighbor](neighbor.md)", None, create=True
    )
    store.write_page(
        project,
        "concepts/neighbor",
        "---\ntype: Concept\nsources:\n- resource: launch.md\n---\n[Launch](launch.md)",
        None,
        create=True,
    )
    store.move(project, "concepts/launch", "concepts/deeper/launch", page["revision"])
    neighbor = store.read_page(project, "concepts/neighbor")
    assert "/concepts/deeper/launch.md" in neighbor["markdown"]
    moved = store.read_page(project, "concepts/deeper/launch")
    assert "/concepts/neighbor.md" in moved["markdown"]
    assert "concepts/neighbor" in moved["backlinks"]
    with pytest.raises(MaceError):
        store.read_page(project, "concepts/launch")


def test_context_budget_provenance_and_empty(store, project):
    md = "---\ntype: Concept\ntitle: Deployment\nsources:\n- id: guide\n  resource: https://example.com/guide\n---\n# Deployment\n\nRun staging.[^guide]\n\n[^guide]: Guide section 3.\n"
    store.write_page(project, "concepts/deploy", md, None, create=True)
    result = store.context(project, "staging", 1024)
    assert token_count(result) == result["token_count"] <= 1024
    assert result["passages"][0]["sources"][0]["id"] == "guide"
    assert "[^guide]" in result["passages"][0]["markdown"]
    assert store.context(project, "zzunknown", 512)["passages"] == []
    # Small cited concepts now fit the tighter envelope; larger pages must still truncate.
    page = store.read_page(project, "concepts/deploy")
    store.write_page(project, "concepts/deploy", md + "More evidence. " * 100, page["revision"])
    limited = store.context(project, "staging", 512)
    assert limited["truncated"]
    assert limited["token_count"] <= 512


def test_export_import_current_pages_and_hashes(store, project, markdown):
    p = store.write_page(project, "concepts/launch", markdown, None, create=True)
    store.write_page(project, "concepts/launch", markdown + "New", p["revision"])
    for full in (False, True):
        archive, _ = export_project(store, project, full)
        imported = import_project(store, archive)["project"]["id"]
        assert imported != project
        assert (
            store.read_page(imported, "concepts/launch")["markdown"]
            == store.read_page(project, "concepts/launch")["markdown"]
        )
        assert not (store.project_dir(imported) / "history").exists()
        with zipfile.ZipFile(io.BytesIO(archive)) as z:
            assert not any(
                "secret" in n or "state.sqlite" in n or "staging" in n or n.startswith("history/")
                for n in z.namelist()
            )


@pytest.mark.parametrize("name", ["../escape.md", "/tmp/escape.md", "wiki/../escape.md", "wiki\\escape.md"])
def test_archive_escape(store, name):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(name, "---\ntype: Concept\n---\nBad")
    with pytest.raises(MaceError):
        import_project(store, buf.getvalue())
    assert store.projects()["items"] == []


def test_legacy_archive_import_skips_page_history(store, project, markdown):
    import json

    from mace.util import digest, dumps

    store.write_page(project, "concepts/launch", markdown, None, create=True)
    archive, _ = export_project(store, project, full=True)
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        files = {name: z.read(name) for name in z.namelist()}
    manifest = json.loads(files.pop("mace-manifest.json"))
    files["history/old.json"] = b'{"before": {}, "after": {}}'
    manifest["files"] = {name: digest(data) for name, data in files.items()}
    legacy = io.BytesIO()
    with zipfile.ZipFile(legacy, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
        z.writestr("mace-manifest.json", dumps(manifest))
    imported = import_project(store, legacy.getvalue())
    pid = imported["project"]["id"]
    assert any("history was omitted" in warning for warning in imported["warnings"])
    assert not (store.project_dir(pid) / "history").exists()
    assert "staging checks" in store.read_page(pid, "concepts/launch")["body"]


def test_crash_recovery_rolls_forward_whole_change_set(tmp_path, markdown):
    data = tmp_path / "recover"
    s = Store(data)
    pid = s.create_project("Recovery")["id"]
    real_apply = s._apply

    def fail_midway(root, record):
        first = next(iter(record["after"]))
        real_apply(root, {**record, "after": {first: record["after"][first]}})
        raise RuntimeError("simulated process loss")

    s._apply = fail_midway
    with pytest.raises(RuntimeError):
        s.publish(
            pid,
            {"concepts/a": markdown, "concepts/b": markdown},
            {"concepts/a": None, "concepts/b": None},
            "test",
            "Atomic batch",
        )
    s.close()
    reopened = Store(data)
    assert reopened.read_page(pid, "concepts/a")["body"] == reopened.read_page(pid, "concepts/b")["body"]
    assert "concepts/b" in reopened.read_page(pid, "index")["body"]
    assert not list((reopened.project_dir(pid) / "journal").iterdir())
    reopened.close()


def test_second_process_refused(store):
    with pytest.raises(MaceError, match="Another MACE"):
        Store(store.root)


def test_explicit_automatic_management_and_metadata_preservation(store, project, markdown):
    page = store.write_page(project, "concepts/launch", markdown, None, create=True)
    auto = store.set_protection(project, "concepts/launch", page["revision"], False)
    assert not auto["protected"]
    store.publish(
        project,
        {"concepts/launch": auto["markdown"] + "\nUpdated from evidence."},
        {"concepts/launch": auto["revision"]},
        "mace/0.1",
        "Automatic update",
        automatic=True,
    )
    assert "custom_field: preserved" in store.read_page(project, "concepts/launch")["markdown"]


def test_external_race_is_preserved_during_publication(store, project, markdown):
    page = store.write_page(project, "concepts/launch", markdown, None, create=True)
    actual_apply = store._apply

    def race(root, record):
        (root / "wiki/concepts/launch.md").write_text(markdown + "\nConcurrent external edit")
        actual_apply(root, record)

    store._apply = race
    store.write_page(project, "concepts/launch", markdown + "\nAccepted service edit", page["revision"])
    preserved = list((store.project_dir(project) / "staging/external-conflicts").rglob("*.md"))
    assert len(preserved) == 1
    assert "Concurrent external edit" in preserved[0].read_text()


def test_idempotency_rejects_reused_key_for_different_content(store, project, markdown):
    store.write_page(project, "concepts/launch", markdown, None, create=True, key="request-one")
    with pytest.raises(MaceError, match="Idempotency"):
        store.write_page(
            project, "concepts/launch", markdown + "Changed", None, create=True, key="request-one"
        )


@pytest.mark.parametrize(
    "stage",
    ["before_journal", "after_journal", "first_file", "all_files", "receipt", "before_index", "after_index"],
)
def test_process_death_at_publication_boundaries(tmp_path, markdown, stage):
    import subprocess
    import sys

    data_dir = tmp_path / "kill-test"
    initial = Store(data_dir)
    pid = initial.create_project("Kill recovery")["id"]
    initial.close()
    script = r"""
import os, sys
from pathlib import Path
import mace.store as module
from mace.store import Store
root, pid, stage = sys.argv[1:]
s = Store(Path(root))
real_write = module.atomic_write
real_apply = s._apply
real_index = s._index_changes
real_receipt = s._save_receipt

def write(path, data):
    if stage == 'before_journal' and path.parent.name == 'journal': os._exit(91)
    real_write(path, data)
    if stage == 'after_journal' and path.parent.name == 'journal': os._exit(91)

def apply(root, record):
    if stage == 'first_file':
        first = next(iter(record['after']))
        real_apply(root, {**record, 'after': {first: record['after'][first]}})
        os._exit(91)
    real_apply(root, record)
    if stage == 'all_files': os._exit(91)

def index(pid, changes, *attribution):
    if stage == 'before_index': os._exit(91)
    real_index(pid, changes, *attribution)
    if stage == 'after_index': os._exit(91)

def receipt(pid, record):
    real_receipt(pid, record)
    if stage == 'receipt': os._exit(91)

s._save_receipt = receipt
module.atomic_write = write
s._apply = apply
s._index_changes = index
md = '---\ntype: Concept\n---\nDurable evidence.'
s.publish(pid, {'concepts/a': md, 'concepts/b': md}, {'concepts/a': None, 'concepts/b': None}, 'test', 'Crash transaction', key='crash')
"""
    result = subprocess.run([sys.executable, "-c", script, str(data_dir), pid, stage])
    assert result.returncode == 91
    recovered = Store(data_dir)
    ids = {p["concept_id"] for p in recovered.pages(pid)["items"]}
    if stage == "before_journal":
        assert "concepts/a" not in ids and "concepts/b" not in ids
    else:
        assert {"concepts/a", "concepts/b"} <= ids
        assert recovered.receipt(pid, "crash")
        # Replay records the publication once, with its attribution, at each crash point.
        for cid in ("concepts/a", "concepts/b"):
            assert [(i["actor"], i["message"]) for i in recovered.history(pid, cid)["items"]] == [
                ("test", "Crash transaction")
            ]
        assert "wiki/concepts/a.md" in recovered.receipt(pid, "crash")["paths"]
        assert not (recovered.project_dir(pid) / "history").exists()
    recovered.close()


def test_receipts_are_compact_and_survive_restart(tmp_path, markdown):
    data = tmp_path / "receipts"
    store = Store(data)
    project = store.create_project("Compact")["id"]
    page = store.write_page(project, "concepts/launch", markdown, None, create=True, key="create")
    receipt = store.receipt(project, "create")
    assert "wiki/concepts/launch.md" in receipt["paths"]
    assert "before" not in receipt and "after" not in receipt
    assert markdown not in str(receipt)
    for i in range(10):
        page = store.write_page(project, "concepts/launch", markdown + str(i), page["revision"])
    with store.sql() as db:
        assert db.execute("SELECT count(*) FROM receipts").fetchone()[0] == 1
    store.close()
    reopened = Store(data)
    try:
        assert reopened.receipt(project, "create") == receipt
        retry = reopened.write_page(project, "concepts/launch", markdown, None, create=True, key="create")
        assert retry["revision"] == page["revision"]
        assert not (reopened.project_dir(project) / "history").exists()
    finally:
        reopened.close()


def test_legacy_receipts_migrate_without_reactivating_history(tmp_path, markdown):
    import base64
    import json

    from mace.util import digest

    data = tmp_path / "legacy"
    store = Store(data)
    project = store.create_project("Legacy")["id"]
    page = store.write_page(project, "concepts/launch", markdown, None, create=True)
    legacy = store.project_dir(project) / "history"
    legacy.mkdir()
    record = {
        "id": "old-transaction",
        "key": "legacy-create",
        "message": "Create concepts/launch",
        "request_hash": digest(markdown.encode()),
        "before": {"wiki/concepts/launch.md": None},
        "after": {"wiki/concepts/launch.md": base64.b64encode(page["markdown"].encode()).decode()},
    }
    (legacy / "old.json").write_text(json.dumps(record))
    with store.sql() as db:
        db.execute("PRAGMA user_version=2")
    store.close()
    reopened = Store(data)
    try:
        retry = reopened.write_page(
            project, "concepts/launch", markdown, None, create=True, key="legacy-create"
        )
        assert retry["revision"] == page["revision"]
        receipt = reopened.receipt(project, "legacy-create")
        assert receipt["paths"] == ["wiki/concepts/launch.md"]
        assert "after" not in receipt
        assert list(legacy.iterdir()) == [legacy / "old.json"]
        archive, _ = export_project(reopened, project, full=True)
        with zipfile.ZipFile(io.BytesIO(archive)) as z:
            assert not any(name.startswith("history/") for name in z.namelist())
    finally:
        reopened.close()


def test_context_excludes_captured_text_until_requested(store, project):
    reference = (
        "---\ntype: Reference\ntitle: Deployment source\n---\n# Deployment source\nDetailed staging evidence."
    )
    concept = "---\ntype: Concept\ntitle: Deployment\nsources:\n- resource: /references/source/capture.md\n---\n# Deployment\nUse staging. [Evidence](/references/source/capture.md)"
    store.write_page(project, "concepts/deploy", concept, None, create=True)
    store.publish(
        project,
        {},
        {},
        "test",
        "Capture evidence",
        extra={
            "wiki/references/source/capture.md": reference.encode(),
        },
    )
    assert any(
        hit["concept_id"].startswith("references/") for hit in store.search(project, "staging")["items"]
    )
    context = store.context(project, "staging", 8000)
    assert [p["concept_id"] for p in context["passages"]] == ["concepts/deploy"]
    assert context["passages"][0]["sources"]
    assert "revision" not in context["passages"][0]
    assert "project_revision" not in context
    assert store.context(project, "Detailed", 8000)["passages"] == []
    explicit = store.context(project, "Detailed", 8000, seed_pages=["references/source/capture"])
    assert explicit["passages"][0]["concept_id"] == "references/source/capture"
    assert token_count(explicit) == explicit["token_count"] <= 8000


UNINDEXABLE = [
    "---\ntype: Concept\n---\n\n[a](http://[b)\n",
    "---\ntype: Concept\n---\n\n[a](http://[example]/x)\n",
    "---\ntype: Concept\nmace:\n  2024-01-01: x\n---\n\nText\n",
]


@pytest.mark.parametrize("markdown", UNINDEXABLE)
def test_page_content_cannot_block_publication_or_restart(tmp_path, markdown):
    """Indexing runs after the journal commit point. It must be total for page content."""
    root = tmp_path / "data"
    store = Store(root)
    project = store.create_project("Research")["id"]
    try:
        store.write_page(project, "concepts/a", markdown, None, create=True)
    except MaceError as exc:
        assert exc.code == "VALIDATION_ERROR"  # Refused before the commit point.
    # Source text and external edits reach the index without validation.
    store._transaction(project, {"wiki/references/s/h.md": markdown.encode()}, "human:owner", "Capture")
    (root / "projects" / project / "wiki/concepts/external.md").parent.mkdir(exist_ok=True)
    (root / "projects" / project / "wiki/concepts/external.md").write_text(markdown)
    store.rescan(project)
    assert store.project(project)["id"] == project
    assert not list((root / "projects" / project / "journal").glob("*.json"))
    store.close()
    reopened = Store(root)
    assert reopened.project(project)["id"] == project
    reopened.close()


def test_unreplayable_journal_is_set_aside(tmp_path):
    root = tmp_path / "data"
    store = Store(root)
    project = store.create_project("Research")["id"]
    store.close()
    journal = root / "projects" / project / "journal/bad.json"
    journal.write_text('{"id":"bad","after":{"wiki/a.md":"not base64!"}}')
    reopened = Store(root)
    assert reopened.project(project)["id"] == project
    assert not journal.exists() and journal.with_suffix(".failed").exists()
    assert any("could not be replayed" in i["diagnostic"] for i in reopened.diagnostics(project)["items"])
    reopened.close()


def test_change_log_stays_bounded(store, project, markdown, monkeypatch):
    import mace.store

    monkeypatch.setattr(mace.store, "LOG_ENTRIES", 4)
    page = store.write_page(project, "concepts/launch", markdown, None, create=True)
    for i in range(6):
        page = store.write_page(project, "concepts/launch", markdown + f"\nEdit {i}.", page["revision"])
    log = store.read_page(project, "log")["markdown"]
    assert log.count("\n## ") == 5 and log.count("## Older entries") == 1
    assert log.index("Edit concepts/launch") < log.index("## Older entries")
