"""Zip import/export with bounded expansion, integrity checks, and no extraction APIs."""

import io
import json
import stat
import uuid
import zipfile

from . import okf
from .errors import MaceError
from .util import check_layout, digest, dumps, now, plain_line, safe_path
from .zipsafe import read_entry

MAX_ARCHIVE = 256 * 1024 * 1024
MAX_EXPANDED = 512 * 1024 * 1024


def export_project(store, project_id, full=False):
    with store.lock(project_id):
        store.rescan(project_id)
        project = store.project(project_id)
        diagnostics = store.diagnostics(project_id)["items"]
        if diagnostics:
            raise MaceError(
                "VALIDATION_ERROR", "Repair invalid Markdown before exporting.", diagnostics=diagnostics
            )
        root = store.project_dir(project_id)
        data = io.BytesIO()
        manifest = {}
        with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as z:
            paths = list((root / "wiki").rglob("*"))
            if full:
                paths += [root / "project.json"]
            total = 0
            for path in paths:
                safe_path(root, path.relative_to(root).as_posix())
                if not path.is_file():
                    continue
                content = path.read_bytes()
                total += len(content)
                if total > MAX_EXPANDED:
                    raise MaceError("LIMIT_EXCEEDED", "Project exceeds the 512 MiB archive limit.")
                rel = path.relative_to(root if full else root / "wiki").as_posix()
                z.writestr(rel, content)
                manifest[rel] = digest(content)
            z.writestr(
                "mace-manifest.json",
                dumps({"format": "mace-project-v1" if full else "okf", "files": manifest}),
            )
        return data.getvalue(), project["id"] + (".project.zip" if full else ".okf.zip")


def import_project(store, payload, name="Imported knowledge"):
    if len(payload) > MAX_ARCHIVE:
        raise MaceError("LIMIT_EXCEEDED", "Archive exceeds 256 MiB.")
    files, total = {}, 0
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as z:
            if len(z.infolist()) > 20000:
                raise MaceError("LIMIT_EXCEEDED", "Archive contains too many entries.")
            for info in z.infolist():
                rel = info.filename.rstrip("/")
                safe_path(store.root / "import-validation", rel)
                if stat.S_ISLNK(info.external_attr >> 16) or info.flag_bits & 1:
                    raise MaceError("VALIDATION_ERROR", "Symlinks and encrypted archives are unsupported.")
                if info.is_dir():
                    continue
                if rel in files:
                    raise MaceError("VALIDATION_ERROR", "Duplicate archive path.")
                total += info.file_size
                if total > MAX_EXPANDED or info.file_size > 50 * 1024 * 1024:
                    raise MaceError("LIMIT_EXCEEDED", "Archive expansion exceeds limits.")
                # Declared sizes are untrusted: inflate under the declared bound and verify it.
                files[rel] = read_entry(payload, info)
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError):
        raise MaceError("VALIDATION_ERROR", "Invalid or unsupported zip archive.") from None
    manifest = files.pop("mace-manifest.json", None)
    try:
        if manifest:
            manifest = json.loads(manifest)
            if manifest["files"] != {p: digest(v) for p, v in files.items()}:
                raise MaceError("VALIDATION_ERROR", "Archive integrity check failed.")
        full = bool(manifest and manifest["format"] == "mace-project-v1")
        original = json.loads(files.get("project.json", b"{}")) if full else {}
        if (
            not isinstance(original, dict)
            or not isinstance(original.get("name", name), str)
            or not isinstance(original.get("description", ""), str)
        ):
            raise MaceError("VALIDATION_ERROR", "Invalid project metadata.")
        wiki = {p[5:] if full else p: data for p, data in files.items() if not full or p.startswith("wiki/")}
        if not wiki or not any(p.endswith(".md") for p in wiki):
            raise MaceError("VALIDATION_ERROR", "Archive has no Markdown bundle.")
        # A page inside the file of another page, or a name that is too long, cannot be written.
        # The check runs before the project exists, at a path of the same length, and with the
        # two pages that every project has.
        folder = store.root / "projects" / ("0" * 36) / "wiki"
        check_layout(folder, {"index.md": b"", "log.md": b"", **wiki})
        warnings = []
        ids = {p[:-3] for p in wiki if p.endswith(".md")}
        for rel, data in wiki.items():
            if rel.endswith(".md"):
                try:
                    meta, body = okf.parse(data.decode("utf-8"), rel)
                except MaceError as exc:
                    # Name the page, so that the owner can repair it and import again.
                    raise MaceError(exc.code, f"{rel}: {exc.message}", exc.status) from None
                warnings += [f"{rel}: broken link {i}" for i in okf.links(rel, body, meta) if i not in ids]
                source = meta.get("mace", {}).get("source")
                if source and rel.startswith("references/"):
                    if (
                        not isinstance(source, dict)
                        or not isinstance(source.get("id"), str)
                        or not isinstance(source.get("hash"), str)
                    ):
                        raise MaceError("VALIDATION_ERROR", "Malformed captured-source metadata.")
                    asset = "assets/" + source["id"] + "/" + source["hash"] + ".bin"
                    safe_path(store.root / "import-validation", asset)
                    if asset not in wiki or digest(wiki[asset]) != source["hash"]:
                        raise MaceError("VALIDATION_ERROR", "Captured source hash does not match its asset.")
        if full and any(path.startswith("history/") for path in files):
            warnings.append("Legacy page history was omitted; only the current wiki was imported.")
    except (ValueError, KeyError, TypeError, UnicodeError):
        raise MaceError("VALIDATION_ERROR", "Invalid archive metadata or text encoding.") from None
    # Create only after the complete input has passed validation. Imported IDs are always fresh.
    # A bundle's name is someone else's text: keep it to one plain line, as names are shown.
    p = store.create_project(
        plain_line(original.get("name", name), 120) or name, original.get("description", "")
    )
    with store.lock(p["id"]):
        # Imported pages get the same tag spelling as every other write.
        changes = {
            "wiki/" + path: okf.normalize_page(
                okf.imported_verification(data.decode("utf-8"), path), path
            ).encode()
            if path.endswith(".md") and not okf.reserved(path)
            else data
            for path, data in wiki.items()
        }
        p = {k: v for k, v in p.items() if k not in ("page_count", "source_count", "connected")}
        p.update(revision=str(uuid.uuid4()), updated_at=now())
        changes["project.json"] = dumps(p).encode()
        store._transaction(p["id"], changes, "human:owner", "Import project")
    return {
        "project": store.project(p["id"]),
        "warnings": warnings,
        "original_project_id": original.get("id"),
    }
