"""A bundle folder named like a file that MACE writes, or like another page's file, is refused."""

import io
import logging
import zipfile

import pytest

from mace.archives import import_project
from mace.errors import MaceError
from mace.store import Store

PAGE = "---\ntype: Concept\ntitle: {0}\n---\n\n{0}.\n"


def bundle(paths):
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as z:
        for path in paths:
            z.writestr(path, PAGE.format(path.rsplit("/", 1)[-1][:-3] or "Page"))
    return archive.getvalue()


@pytest.mark.parametrize(
    ("bad", "others"),
    [
        ("concepts/x/index.md/y.md", ["concepts/ok.md", "concepts/x/z.md"]),
        ("concepts/x/index.md/y.md", ["concepts/ok.md"]),
        ("concepts/x/INDEX.MD/y.md", ["concepts/ok.md"]),
        ("concepts/log.md/y.md", ["concepts/ok.md"]),
        ("index.md/y.md", ["concepts/ok.md"]),
        # A folder named like the file of another page of the bundle.
        ("concepts/ok.md/y.md", ["concepts/ok.md"]),
        ("concepts/OK.md/y.md", ["concepts/ok.md"]),
    ],
)
def test_import_refuses_a_folder_named_like_a_file_and_names_it(store, bad, others):
    with pytest.raises(MaceError) as refused:
        import_project(store, bundle([bad, *others]))
    assert refused.value.code == "VALIDATION_ERROR"
    assert bad in refused.value.message
    assert store.projects()["items"] == []


def test_writes_refuse_a_folder_named_like_a_generated_file(store, project):
    store.write_page(project, "concepts/x/z", PAGE.format("Z"), None, create=True)
    with pytest.raises(MaceError) as refused:
        store.write_page(project, "concepts/x/index.md/y", PAGE.format("Y"), None, create=True)
    assert refused.value.code == "VALIDATION_ERROR" and "index.md" in refused.value.message
    # The project still works.
    store.write_page(project, "concepts/ok", PAGE.format("Ok"), None, create=True)


def test_startup_skips_such_a_folder_already_on_disk(tmp_path, caplog):
    """A data directory from before this check, or changed by an editor, holds such a layout."""
    root = tmp_path / "data"
    store = Store(root)
    project = store.create_project("Research")["id"]
    ok = store.write_page(project, "concepts/ok", PAGE.format("Ok"), None, create=True)
    store.write_page(project, "concepts/x/z", PAGE.format("Z"), None, create=True)
    store.close()
    wiki = root / "projects" / project / "wiki"
    (wiki / "concepts/x/index.md").unlink()
    (wiki / "concepts/x/index.md").mkdir()
    (wiki / "concepts/x/index.md/y.md").write_text(PAGE.format("Y"))
    for start in range(3):
        if start == 1:
            (wiki / "concepts/new.md").write_text(PAGE.format("New"))  # As an editor would.
        with caplog.at_level(logging.WARNING, logger="mace.store"):
            store = Store(root)
        diagnostics = {d["id"]: d["diagnostic"] for d in store.diagnostics(project)["items"]}
        assert "index.md" in diagnostics["concepts/x/index.md/y"]
        assert store.read_page(project, "concepts/x/z")["title"] == "Z"
        store.close()
    assert "concepts/x/index.md" in caplog.text
    # The owner can still change the project, and the folder's files are left as they are.
    store = Store(root)
    ok = store.read_page(project, "concepts/ok")
    store.write_page(project, "concepts/ok", PAGE.format("Ok") + "More.\n", ok["revision"])
    store.write_page(project, "concepts/x/w", PAGE.format("W"), None, create=True)
    z = store.read_page(project, "concepts/x/z")
    store.move(project, "concepts/x/z", "concepts/z", z["revision"])
    assert store.read_page(project, "concepts/new")["title"] == "New"
    other = store.create_project("Other")["id"]
    store.write_page(other, "concepts/a", PAGE.format("A"), None, create=True)
    assert (wiki / "concepts/x/index.md/y.md").read_text() == PAGE.format("Y")
    store.close()
