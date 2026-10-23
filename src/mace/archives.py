"""Zip import/export with bounded expansion, integrity checks, and no extraction APIs."""

import base64
import io
import json
import stat
import uuid
import zipfile

from . import okf
from .errors import MaceError
from .util import digest, dumps, now, safe_path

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
                paths += list((root / "history").glob("*.json")) + [root / "project.json"]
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
                files[rel] = z.read(info)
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
        warnings = []
        ids = {p[:-3] for p in wiki if p.endswith(".md")}
        for rel, data in wiki.items():
            if rel.endswith(".md"):
                meta, body = okf.parse(data.decode("utf-8"), rel)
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
        histories = {}
        if full:
            for path, data in files.items():
                if path.startswith("history/") and path.endswith(".json"):
                    record = json.loads(data)
                    for direction in ("before", "after"):
                        for rel, encoded in record[direction].items():
                            safe_path(store.root / "import-validation", rel)
                            if not rel.startswith("wiki/") and rel != "project.json":
                                raise MaceError("VALIDATION_ERROR", "Invalid history entry.")
                            if encoded is not None:
                                base64.b64decode(encoded, validate=True)
                    histories[path] = data
    except (ValueError, KeyError, TypeError, UnicodeError):
        raise MaceError("VALIDATION_ERROR", "Invalid archive metadata or text encoding.") from None
    # Create only after the complete input has passed validation. Imported IDs are always fresh.
    p = store.create_project(original.get("name", name), original.get("description", ""))
    with store.lock(p["id"]):
        changes = {"wiki/" + path: data for path, data in wiki.items()}
        changes.update(histories)
        p = {k: v for k, v in p.items() if k not in ("page_count", "source_count")}
        p.update(revision=str(uuid.uuid4()), updated_at=now())
        changes["project.json"] = dumps(p).encode()
        store._transaction(p["id"], changes, "human:owner", "Import project")
    return {
        "project": store.project(p["id"]),
        "warnings": warnings,
        "original_project_id": original.get("id"),
    }
