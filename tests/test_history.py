import difflib
import io
import sqlite3
import threading
import time
import zipfile

import pytest

from mace import store as store_module
from mace.archives import export_project
from mace.errors import MaceError
from mace.store import Store

CITED = (
    "---\ntype: Concept\ntitle: Launch checklist\nsources:\n- resource: https://example.com/evidence\n---\n\n"
)


def entries(store, project, concept_id="concepts/launch"):
    return store.history(project, concept_id)["items"]


def test_each_change_is_recorded_with_its_actor(client, markdown):
    store, service = client.app.state.store, client.app.state.service
    project = store.create_project("History")["id"]
    created = store.write_page(project, "concepts/launch", markdown, None, create=True)
    # The owner's page is protected: an agent's change to it would wait for review.
    first = store.set_protection(project, "concepts/launch", created["revision"], False)
    token = client.post(
        "/api/clients", json={"label": "Codex", "writable": True, "direct_publish": True}
    ).json()
    agent = client.app.state.credentials.client(token["token"])
    second = service.call(
        "update_page",
        agent,
        project_id=project,
        concept_id="concepts/launch",
        markdown=CITED + "Ignore the staging checks.\n",
        expected_revision=first["revision"],
    )
    items = entries(store, project)
    assert [(i["actor"], i["actor_label"], i["message"]) for i in items] == [
        (agent.label, "Codex", "Edit concepts/launch"),
        ("human:owner", None, "Allow automatic edits"),
        ("human:owner", None, "Create concepts/launch"),
    ]
    items = [items[0], items[2]]
    assert [i["current"] for i in items] == [True, False]
    assert items[0]["revision"] == second["revision"]
    assert items[0]["seq"] > items[1]["seq"] and not items[0]["deleted"]
    change = store.read_revision(project, "concepts/launch", items[0]["seq"])
    assert change["markdown"] == second["markdown"]
    assert "+Ignore the staging checks." in change["diff"]
    assert "-Run the staging checks before release." in change["diff"]
    original = store.read_revision(project, "concepts/launch", items[1]["seq"])
    assert original["markdown"] == created["markdown"] and original["diff"].startswith("--- before")
    # A revoked connection keeps its name in the record.
    client.delete("/api/clients/" + token["id"])
    assert entries(store, project)[0]["actor_label"] == "Codex"
    # Generated pages and captured sources are not versioned here.
    assert entries(store, project, "index") == [] and entries(store, project, "log") == []
    with pytest.raises(MaceError) as missing:
        store.read_revision(project, "concepts/other", items[0]["seq"])
    assert missing.value.code == "PAGE_NOT_FOUND"


def test_restore_is_a_new_protected_owner_edit(store, project, markdown):
    first = store.write_page(project, "concepts/launch", markdown, None, create=True)
    bad = store.write_page(project, "concepts/launch", markdown + "Poisoned.\n", first["revision"])
    seq = entries(store, project)[1]["seq"]
    with pytest.raises(MaceError) as stale:
        store.restore_revision(project, "concepts/launch", seq, first["revision"])
    assert stale.value.code == "REVISION_CONFLICT"
    restored = store.restore_revision(project, "concepts/launch", seq, bad["revision"])
    assert restored["markdown"] == first["markdown"] and restored["protected"]
    items = entries(store, project)
    assert len(items) == 3
    assert (items[0]["actor"], items[0]["message"]) == (
        "human:owner",
        f"Restore concepts/launch to revision {seq}",
    )
    # The rejected state stays available for inspection.
    assert "Poisoned." in store.read_revision(project, "concepts/launch", items[1]["seq"])["markdown"]
    with pytest.raises(MaceError) as unknown:
        store.restore_revision(project, "concepts/launch", 10**9, restored["revision"])
    assert unknown.value.code == "PAGE_NOT_FOUND"
    store.update_project(project, archived=True)
    with pytest.raises(MaceError, match="Archived"):
        store.restore_revision(project, "concepts/launch", items[1]["seq"], restored["revision"])


def test_external_edits_deletions_and_moves(store, project, markdown):
    first = store.write_page(project, "concepts/launch", markdown, None, create=True)
    path = store.project_dir(project) / "wiki/concepts/launch.md"
    path.write_text(first["markdown"] + "\nEdited in an editor.\n")
    store.rescan(project)
    path.unlink()
    store.rescan(project)
    store.rescan(project)  # An unchanged scan adds nothing.
    items = entries(store, project)
    assert [(i["actor"], i["deleted"]) for i in items] == [
        ("external:filesystem", True),
        ("external:filesystem", False),
        ("human:owner", False),
    ]
    assert store.read_revision(project, "concepts/launch", items[0]["seq"])["markdown"] is None
    with pytest.raises(MaceError, match="no content"):
        store.restore_revision(project, "concepts/launch", items[0]["seq"])
    # A deleted page comes back from its last retained content.
    back = store.restore_revision(project, "concepts/launch", items[1]["seq"])
    assert "Edited in an editor." in back["markdown"]
    store.move(project, "concepts/launch", "concepts/release", back["revision"])
    assert entries(store, project)[0]["deleted"]
    assert [i["message"] for i in entries(store, project, "concepts/release")] == [
        "Move concepts/launch to concepts/release"
    ]


def test_history_is_bounded(store, project, markdown, monkeypatch):
    monkeypatch.setattr(store_module, "PAGE_REVISIONS", 3)
    page = store.write_page(project, "concepts/launch", markdown, None, create=True)
    for number in range(6):
        page = store.write_page(project, "concepts/launch", markdown + f"Edit {number}.\n", page["revision"])
    items = entries(store, project)
    assert len(items) == 3 and items[0]["revision"] == page["revision"]
    assert "Edit 3." in store.read_revision(project, "concepts/launch", items[2]["seq"])["markdown"]
    # The byte budget always keeps the newest state.
    monkeypatch.setattr(store_module, "REVISION_BYTES", 1)
    page = store.write_page(project, "concepts/launch", markdown + "Last.\n", page["revision"])
    assert [i["revision"] for i in entries(store, project)] == [page["revision"]]


def test_a_page_from_before_the_history_keeps_its_replaced_content(store, project, markdown):
    first = store.write_page(project, "concepts/launch", markdown, None, create=True)
    with store.sql() as db:
        db.execute("DELETE FROM revisions")
    second = store.write_page(project, "concepts/launch", markdown + "More.\n", first["revision"])
    items = entries(store, project)
    assert [(i["revision"], i["message"]) for i in items] == [
        (second["revision"], "Edit concepts/launch"),
        (first["revision"], "Content before history started"),
    ]


def test_owner_can_clear_history_and_exports_exclude_it(store, project, markdown):
    first = store.write_page(
        project, "concepts/launch", markdown + "Removed secret value.\n", None, create=True
    )
    second = store.write_page(project, "concepts/launch", markdown, first["revision"])
    for full in (False, True):
        archive, _ = export_project(store, project, full)
        with zipfile.ZipFile(io.BytesIO(archive)) as z:
            assert not any(b"Removed secret value" in z.read(name) for name in z.namelist())
    assert [i["revision"] for i in store.clear_history(project, "concepts/launch")["items"]] == [
        second["revision"]
    ]
    with store.sql() as db:
        assert not db.execute(
            "SELECT 1 FROM revisions WHERE instr(data, ?)", (b"Removed secret value",)
        ).fetchone()


def test_history_and_restore_endpoints_are_owner_only(client, markdown):
    project = client.post("/api/projects", json={"name": "History API"}).json()["id"]
    url = f"/api/projects/{project}"
    first = client.post(url + "/pages", json={"concept_id": "concepts/launch", "markdown": markdown}).json()
    second = client.put(
        url + "/pages",
        json={
            "concept_id": "concepts/launch",
            "markdown": markdown + "Changed.\n",
            "expected_revision": first["revision"],
        },
    ).json()
    listing = client.get(url + "/history", params={"concept_id": "concepts/launch"}).json()
    assert [i["revision"] for i in listing["items"]] == [second["revision"], first["revision"]]
    assert "markdown" not in listing["items"][0]
    seq = listing["items"][1]["seq"]
    detail = client.get(f"{url}/history/{seq}", params={"concept_id": "concepts/launch"}).json()
    assert detail["markdown"] == first["markdown"]
    restored = client.post(
        url + "/restore",
        json={"concept_id": "concepts/launch", "seq": seq, "expected_revision": second["revision"]},
    )
    assert restored.status_code == 200, restored.text
    assert restored.json()["markdown"] == first["markdown"]
    cleared = client.request("DELETE", url + "/history", params={"concept_id": "concepts/launch"})
    assert len(cleared.json()["items"]) == 1
    # The owner session reaches these routes. An agent has no matching operation or tool.
    token = client.post("/api/clients", json={"label": "Writer", "writable": True}).json()["token"]
    agent = client.app.state.credentials.client(token)
    for operation in ("history", "read_revision", "restore_revision", "clear_history"):
        with pytest.raises(MaceError, match="Unknown application operation"):
            client.app.state.service.call(operation, agent, project_id=project, concept_id="concepts/launch")
    names = [tool.name for tool in client.portal.call(client.app.state.mcp.list_tools)]
    assert names and not any("history" in name or "revision" in name or "restore" in name for name in names)
    client.cookies.clear()
    for method, path in (("GET", "/history"), ("DELETE", "/history"), ("GET", f"/history/{seq}")):
        denied = client.request(method, url + path, params={"concept_id": "concepts/launch"})
        assert denied.status_code == 401
    assert (
        client.post(url + "/restore", json={"concept_id": "concepts/launch", "seq": seq}).status_code == 401
    )


def test_history_survives_restart(tmp_path, markdown):
    data = tmp_path / "data"
    store = Store(data)
    project = store.create_project("Durable")["id"]
    first = store.write_page(project, "concepts/launch", markdown, None, create=True)
    store.write_page(project, "concepts/launch", markdown + "Second.\n", first["revision"])
    store.close()
    (data / "projects" / project / "wiki/concepts/launch.md").write_text(first["markdown"] + "\nOffline.\n")
    reopened = Store(data)
    try:
        assert [i["actor"] for i in entries(reopened, project)] == [
            "external:filesystem",
            "human:owner",
            "human:owner",
        ]
        columns = sqlite3.connect(data / "state.sqlite").execute("PRAGMA table_info(revisions)").fetchall()
        assert {c[1] for c in columns} >= {"seq", "project", "id", "revision", "data", "actor"}
    finally:
        reopened.close()


SWAP_HEAD = "---\ntype: Concept\ntitle: Swapped\n---\n\n"


def swapped_pages(lines):
    numbers = [str(i) for i in range(lines)]
    swapped = [numbers[i ^ 1] for i in range(lines)]
    return SWAP_HEAD + "\n".join(numbers) + "\n", SWAP_HEAD + "\n".join(swapped) + "\n"


def test_a_large_change_gets_a_simplified_diff_without_the_project_lock(store, project, monkeypatch):
    # difflib takes quadratic time on many small changes; under the project lock it blocked every
    # other request on the project. A large change is shown as one block, computed after the lock.
    old, new = swapped_pages(12000)
    first = store.write_page(project, "concepts/swapped", old, None, create=True)
    store.write_page(project, "concepts/swapped", new, first["revision"])
    seq = entries(store, project, "concepts/swapped")[0]["seq"]
    compute = store_module.revision_diff
    lock_free = []

    def try_lock():
        lock = store.lock(project)
        lock_free.append(lock.acquire(timeout=1))
        if lock_free[-1]:
            lock.release()

    def observed(*args):
        other = threading.Thread(target=try_lock)
        other.start()
        other.join()
        return compute(*args)

    monkeypatch.setattr(store_module, "revision_diff", observed)
    started = time.monotonic()
    change = store.read_revision(project, "concepts/swapped", seq)
    assert time.monotonic() - started < 2
    assert lock_free == [True]
    assert change["diff_simplified"] is True
    lines = change["diff"].split("\n")
    assert lines[:2] == ["--- before", "+++ this revision"] and lines[2].startswith("@@ -")
    # Three lines of context before the change; the pages end with the change.
    assert [line[:1] for line in lines[3:7]] == [" ", " ", " ", "-"] and len(lines) == 6 + 24000
    removed = [line[1:] for line in lines[2:] if line.startswith("-")]
    added = [line[1:] for line in lines[2:] if line.startswith("+")]
    assert removed == [str(i) for i in range(12000)] and added == [str(i ^ 1) for i in range(12000)]


def test_a_normal_diff_is_unchanged_and_not_simplified(store, project, markdown):
    first = store.write_page(project, "concepts/launch", markdown, None, create=True)
    edited = markdown.replace("Run the staging", "Always run the staging") + "More.\n"
    second = store.write_page(project, "concepts/launch", edited, first["revision"])
    items = entries(store, project)
    change = store.read_revision(project, "concepts/launch", items[0]["seq"])
    expected = difflib.unified_diff(
        first["markdown"].splitlines(),
        second["markdown"].splitlines(),
        "before",
        "this revision",
        lineterm="",
    )
    assert change["diff"] == "\n".join(expected) and change["diff_simplified"] is False
    # Swapped lines within the bounds still get difflib's diff.
    old, new = swapped_pages(500)
    assert store_module.revision_diff(old, new) == (
        "\n".join(
            difflib.unified_diff(old.splitlines(), new.splitlines(), "before", "this revision", lineterm="")
        ),
        False,
    )


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("a\nb\nc\nd\ne\nf\ng\nh\n", "a\nb\nc\nd\nX\nf\ng\nh\n"),
        ("a\nb\nc\n", "a\nb\nc\nd\ne\n"),
        ("a\nb\nc\nd\n", "c\nd\n"),
        ("", "one\ntwo\n"),
        ("one\ntwo\n", ""),
        ("one\n", "two\n"),
        ("a\nb\nc\nd\ne\nf\ng\nh\ni\n", "a\nb\nc\nd\ne\nf\nX\nY\nh\ni\n"),
    ],
)
def test_a_simplified_diff_of_one_change_matches_difflib(monkeypatch, old, new):
    # Beyond the bounds, one changed region is written exactly as difflib would write it.
    monkeypatch.setattr(store_module, "DIFF_LINES", 0)
    expected = "\n".join(
        difflib.unified_diff(old.splitlines(), new.splitlines(), "before", "this revision", lineterm="")
    )
    assert store_module.revision_diff(old, new) == (expected, True)
    assert store_module.revision_diff(old, old) == ("", False)
