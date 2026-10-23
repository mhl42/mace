import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from .errors import MaceError


def now():
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def digest(data: bytes):
    return hashlib.sha256(data).hexdigest()


def dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def fsync_dir(path: Path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, name = tempfile.mkstemp(prefix=".mace-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(name, path)
        fsync_dir(path.parent)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def safe_path(root: Path, relative: str):
    p = PurePosixPath(relative)
    if (
        not relative
        or p.is_absolute()
        or "\\" in relative
        or "\x00" in relative
        or any(x in {"", ".", ".."} for x in relative.split("/"))
    ):
        raise MaceError("VALIDATION_ERROR", "Invalid relative path.")
    target = root
    for part in p.parts:
        target = target / part
        if target.is_symlink():
            raise MaceError("VALIDATION_ERROR", "Symbolic links are not allowed.")
    if not target.resolve().is_relative_to(root.resolve()):
        raise MaceError("VALIDATION_ERROR", "Path escapes the project.")
    return target


def page_path(concept_id: str):
    if len(concept_id) > 240 or concept_id.endswith(".md") or ":" in concept_id:
        raise MaceError("VALIDATION_ERROR", "Use a relative concept ID without .md.")
    safe_path(Path("/bundle"), concept_id)
    return concept_id + ".md"


def paginate(items, cursor: str | None = None, limit: int = 100):
    try:
        offset = int(cursor or 0)
    except ValueError:
        raise MaceError("VALIDATION_ERROR", "Invalid cursor.") from None
    if offset < 0 or not 1 <= limit <= 200:
        raise MaceError("VALIDATION_ERROR", "Limit must be 1–200 and cursor non-negative.")
    return {
        "items": items[offset : offset + limit],
        "next_cursor": str(offset + limit) if offset + limit < len(items) else None,
    }


def token_count(value):
    # byte-v1: a deterministic byte tokenizer. Conservative, offline, and auditable.
    return len((value if isinstance(value, str) else dumps(value)).encode("utf-8"))
