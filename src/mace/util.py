import errno
import hashlib
import json
import os
import tempfile
import unicodedata
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from urllib.parse import quote

from .errors import MaceError


def plain_line(text, limit=None):
    """Text as one plain line: no control, format or bidirectional characters, whitespace collapsed,
    and at most `limit` characters, the last of them an ellipsis when it was cut."""
    kept = "".join(
        " " if c.isspace() else c
        for c in str(text)
        if c.isspace() or unicodedata.category(c) not in ("Cc", "Cf")
    )
    line = " ".join(kept.split())
    if limit is not None and len(line) > limit:
        line = line[: limit - 1].rstrip() + "…"
    return line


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
        # No file system holds a name of more than 255 bytes: such a path names no file.
        or any(len(x.encode("utf-8", "surrogatepass")) > 255 for x in relative.split("/"))
    ):
        raise MaceError("VALIDATION_ERROR", "Invalid relative path.")
    target = root
    for part in p.parts:
        target = target / part
        try:
            linked = target.is_symlink()
        except OSError as exc:
            # macOS refuses a path of more than 1,024 bytes; before Python 3.14 is_symlink raises that.
            if exc.errno != errno.ENAMETOOLONG:
                raise
            raise MaceError("VALIDATION_ERROR", "The path is too long.") from None
        if linked:
            raise MaceError("VALIDATION_ERROR", "Symbolic links are not allowed.")
    if not target.resolve().is_relative_to(root.resolve()):
        raise MaceError("VALIDATION_ERROR", "Path escapes the project.")
    return target


def exact_case(root: Path, relative: str):
    """Refuse a path that reaches an existing file or folder through a different spelling of its case.

    On case-insensitive file systems (APFS, NTFS) References/x and references/x are one file, so a
    check on the spelling alone could be passed by changing the case.
    """
    target = root
    for part in PurePosixPath(relative).parts:
        parent, target = target, target / part
        if not os.path.lexists(target):
            return
        if part not in os.listdir(parent):
            raise MaceError(
                "VALIDATION_ERROR", f"{relative!r} differs only in letter case from an existing path."
            )


# Characters that change the direction of the text around them, and so disguise a name.
DIRECTION_CONTROLS = {0x061C, 0x200E, 0x200F, *range(0x202A, 0x202F), *range(0x2066, 0x206A)}
NAME_BYTES = 255
# macOS allows 1,024 bytes for a whole path. This leaves room for the temporary name of a write.
PATH_BYTES = 1000


def page_path(concept_id: str):
    """The file of a page that may exist already.

    An earlier version, a bundle, or an editor chose the ID of such a page. It keeps that ID:
    apart from the spelling of reserved names, these are the rules that every version applied.
    ``new_page_path`` has the rules for an ID that is not yet a page.
    """
    if len(concept_id) > 240 or concept_id.endswith(".md") or ":" in concept_id:
        raise MaceError("VALIDATION_ERROR", "Use a relative concept ID without .md.")
    safe_path(Path("/bundle"), concept_id)
    parts = concept_id.split("/")
    # MACE's own folders and generated files have one spelling; another case would alias them
    # on a case-insensitive file system.
    first, last = parts[0], parts[-1]
    if (
        len(parts) > 1
        and first.casefold() in ("references", "assets")
        and first not in ("references", "assets")
    ) or (last.casefold() in ("index", "log") and last not in ("index", "log")):
        raise MaceError("VALIDATION_ERROR", "Use the lowercase spelling of reserved names.")
    return concept_id + ".md"


def new_page_path(concept_id: str):
    """Check an ID that is not yet a page, as the path, the log entry, and the index entry
    that it becomes. The client chooses it."""
    names = concept_id.split("/")
    try:
        longest = max(len(name.encode()) for name in names)
    except UnicodeEncodeError:
        longest = NAME_BYTES
    if (
        # A file name holds 255 bytes, and a character holds up to four.
        longest > NAME_BYTES - 15
        # A line break forges an entry of the change log. A control sequence reaches a terminal.
        # A filesystem can refuse a code point that is unassigned or reserved for private use.
        or any(
            unicodedata.category(c) in ("Cc", "Cn", "Co", "Cs", "Zl", "Zp") or ord(c) in DIRECTION_CONTROLS
            for c in concept_id
        )
        # A folder named like a page takes the place of that page.
        or any(name != name.strip() or name.casefold().endswith(".md") for name in names)
    ):
        raise MaceError(
            "VALIDATION_ERROR",
            "Use a relative concept ID without .md, control characters, or spaces around a name. "
            "A name holds at most 240 bytes.",
        )
    return page_path(concept_id)


def one_line(text: str):
    """Text for one line of a generated page: no line breaks, controls, or direction controls."""
    kept = (
        " "
        if c.isspace() or unicodedata.category(c) in ("Cc", "Zl", "Zp") or ord(c) in DIRECTION_CONTROLS
        else c
        for c in text
    )
    return " ".join("".join(kept).split())


def link_text(text: str):
    """Text that stands inside or beside a generated link: one line, and no brackets, so that
    it cannot open or close a link of its own. A "<" is escaped, so that it cannot start an
    autolink such as <https://example.com>, and so is a backslash, so that the text cannot
    cancel that escape or escape the bracket that closes the link. Rendered, the escapes do
    not show."""
    return one_line(text.replace("[", "").replace("]", "").replace("\\", "\\\\").replace("<", "\\<"))


def page_link(concept_id: str):
    """The destination of a generated link to a page. ``okf.target_id`` reads it back.

    A page from a bundle or an earlier version can have any ID. Whatever it holds, the
    destination is one token for a Markdown reader: spaces, controls, brackets, and the
    characters that a URL gives a meaning are percent-encoded.
    """
    return (
        "/"
        + "".join(
            quote(c) if c in '()<>[]%#?"' or c.isspace() or unicodedata.category(c)[0] == "C" else c
            for c in concept_id
        )
        + ".md"
    )


# File names that MACE writes in folders of a bundle (the generated indexes and the log), in any case.
GENERATED_NAMES = ("index.md", "log.md")


def check_layout(root: Path, changes):
    """Refuse a change set that the filesystem cannot hold. Call before the commit point.

    ``changes`` maps relative paths to content, or to None for a deletion. A failure while the
    files are applied leaves a journal that can never replay.
    """
    written = {rel.casefold() for rel, data in changes.items() if data is not None}
    for rel in changes:
        names = rel.split("/")
        parents = ["/".join(names[:i]) for i in range(1, len(names))]
        if any(name.casefold() in GENERATED_NAMES for name in names[:-1]):
            raise MaceError(
                "VALIDATION_ERROR",
                f"{rel}: a folder cannot be named index.md or log.md; MACE writes files of these names.",
            )
        try:
            fits = all(len(name.encode()) <= NAME_BYTES for name in names)
            # A file that is already there shows that this filesystem holds its path.
            fits = fits and (len(str(root / rel).encode()) <= PATH_BYTES or (root / rel).is_file())
        except (UnicodeEncodeError, OSError):
            fits = False
        if (
            not fits
            or (root / rel).is_dir()
            or any(parent.casefold() in written or (root / parent).is_file() for parent in parents)
        ):
            raise MaceError(
                "VALIDATION_ERROR",
                f"{rel}: the path is too long, or it collides with a file or a folder of this project.",
            )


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
