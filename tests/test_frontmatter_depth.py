"""Frontmatter nests at most okf.MAX_FRONTMATTER_DEPTH levels: deeper trees broke rendering and JSON."""

import io
import zipfile

import pytest

from mace import okf
from mace.archives import import_project
from mace.errors import MaceError
from mace.store import Store


def nested(levels):
    """A page whose frontmatter has `levels` levels: the top mapping, then lists inside it."""
    return f"---\ntype: Concept\ntitle: Deep\nx: {'[' * (levels - 1)}{']' * (levels - 1)}\n---\n\nDeep.\n"


def bundle(pages):
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        for path, text in pages.items():
            z.writestr(path, text)
    return archive.getvalue()


OK = "---\ntype: Concept\ntitle: {0}\n---\n\nSee [deep](deep.md).\n"


def test_parse_refuses_frontmatter_deeper_than_the_limit():
    assert okf.MAX_FRONTMATTER_DEPTH == 32
    meta, _ = okf.parse(nested(32), "concepts/deep.md")
    assert meta["title"] == "Deep"
    okf.render(meta, "Deep.\n")
    for levels in (33, 400):
        with pytest.raises(MaceError) as refused:
            okf.parse(nested(levels), "concepts/deep.md")
        assert refused.value.code == "VALIDATION_ERROR" and "32 levels" in refused.value.message
    mapping = "---\ntype: Concept\ntitle: Deep\n" + "".join(" " * n + f"k{n}:\n" for n in range(40)) + "---\n"
    with pytest.raises(MaceError, match="32 levels"):
        okf.parse(mapping, "concepts/deep.md")


def test_import_and_writes_refuse_deep_frontmatter(client):
    store = client.app.state.store
    with pytest.raises(MaceError) as refused:
        import_project(store, bundle({"concepts/deep.md": nested(400), "concepts/ok.md": OK.format("Ok")}))
    assert refused.value.code == "VALIDATION_ERROR" and refused.value.message.startswith("concepts/deep.md: ")
    assert store.projects()["items"] == []
    project = store.create_project("Writes")["id"]
    owner = client.post(
        f"/api/projects/{project}/pages", json={"concept_id": "concepts/deep", "markdown": nested(400)}
    )
    assert owner.status_code == 400 and owner.json()["error"]["code"] == "VALIDATION_ERROR"
    token = client.post(
        "/api/clients", json={"label": "Codex", "writable": True, "direct_publish": True}
    ).json()
    agent = client.app.state.credentials.client(token["token"])
    with pytest.raises(MaceError) as agent_write:
        client.app.state.service.call(
            "create_page", agent, project_id=project, concept_id="concepts/deep", markdown=nested(400)
        )
    assert agent_write.value.code == "VALIDATION_ERROR"


def test_a_stored_deep_page_is_set_aside_and_stops_nothing(tmp_path, monkeypatch):
    """A page that an earlier version imported, or an editor wrote, before the limit."""
    root = tmp_path / "data"
    store = Store(root)
    monkeypatch.setattr(okf, "MAX_FRONTMATTER_DEPTH", 1000, raising=False)
    payload = bundle(
        {"concepts/deep.md": nested(400), "concepts/a.md": OK.format("A"), "concepts/b.md": OK.format("B")}
    )
    project = import_project(store, payload)["project"]["id"]
    monkeypatch.setattr(okf, "MAX_FRONTMATTER_DEPTH", 32, raising=False)
    # Moves rewrite every page of the project; the deep page is skipped like any invalid page.
    b = store.read_page(project, "concepts/b")
    store.move(project, "concepts/b", "concepts/c", b["revision"])
    assert store.read_page(project, "concepts/c")["title"] == "B"
    with pytest.raises(MaceError) as protect:
        store.set_protection(project, "concepts/deep", None, True)
    assert protect.value.code == "VALIDATION_ERROR"
    store.close()
    # After a restart, the page has a diagnostic, like any other page that fails validation.
    store = Store(root)
    with pytest.raises(MaceError) as read:
        store.read_page(project, "concepts/deep")
    assert read.value.code == "VALIDATION_ERROR" and "32 levels" in read.value.message
    assert [d["id"] for d in store.diagnostics(project)["items"]] == ["concepts/deep"]
    assert "concepts/deep" not in [p["concept_id"] for p in store.pages(project)["items"]]
    a = store.read_page(project, "concepts/a")
    store.move(project, "concepts/a", "concepts/d", a["revision"])
    assert store.read_page(project, "concepts/d")["title"] == "A"
    # The file is kept as it is, for the owner to repair.
    assert (root / "projects" / project / "wiki/concepts/deep.md").read_text() == nested(400)
    store.close()
