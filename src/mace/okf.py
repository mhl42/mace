import hashlib
import json
import posixpath
import re
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit

import yaml

from .errors import MaceError

MAX_PAGE_BYTES = 2 * 1024 * 1024
# Levels of mappings and lists in frontmatter, the top mapping included. The YAML writer and the
# JSON encoder recurse: a page nested a few hundred levels deep could be read but not rendered again.
MAX_FRONTMATTER_DEPTH = 32
# The destination and the optional title of an inline link, from the "](" after its text.
DESTINATION = re.compile(r"\]\(([^\s)]+)(?:\s+[^)]*)?\)")


# Folders only MACE writes: captured source versions and their assets.
SYSTEM_AREAS = ("references", "assets")


def reserved(path):
    # Case-insensitive: on APFS or NTFS concepts/x/INDEX.md is the same file as the generated index.
    return PurePosixPath(path).name.casefold() in {"index.md", "log.md"}


def generated_folder(path):
    """The first folder of `path` named like a file that MACE writes (index.md, log.md), or None.

    Such a folder takes the place of a generated index: nothing inside it can be a page.
    """
    parts = PurePosixPath(path).parts[:-1]
    for n, name in enumerate(parts):
        if reserved(name):
            return "/".join(parts[: n + 1])
    return None


def system_area(concept_id):
    """Whether an ID lies in a folder only MACE writes, in any spelling of its case."""
    return "/" in concept_id and concept_id.split("/", 1)[0].casefold() in SYSTEM_AREAS


# Every new page, from any writer, lives under concepts/, optionally in subfolders by area.
# Imported bundles and pages that already exist elsewhere keep their IDs.
CONCEPT_ID = re.compile(r"concepts(?:/\w[\w.-]*)+")


def is_new_concept_id(concept_id):
    return bool(CONCEPT_ID.fullmatch(concept_id)) and not reserved(concept_id + ".md")


def check_new_concept_id(concept_id):
    if not is_new_concept_id(concept_id):
        raise MaceError(
            "VALIDATION_ERROR",
            f"New pages go under concepts/, for example concepts/companies/oak-security; {concept_id!r} is not "
            "allowed. Each part starts with a letter or digit and holds letters, digits, '.', '_' or '-'.",
        )


def depth(value):
    """How many levels of mappings and lists `value` has: a flat mapping has 1. Without recursion."""
    deepest, pending = 0, [(value, 1)]
    while pending:
        item, level = pending.pop()
        if isinstance(item, dict):
            children = item.values()
        elif isinstance(item, (list, tuple)):
            children = item
        else:
            continue
        deepest = max(deepest, level)
        if deepest > MAX_FRONTMATTER_DEPTH:
            break
        pending.extend((child, level + 1) for child in children)
    return deepest


def json_depth(text):
    """The nesting of a JSON text, counted without decoding it: strings are skipped."""
    deepest = level = 0
    for token in re.finditer(r'"(?:[^"\\]|\\.)*"|[\[{]|[\]}]', text):
        mark = token.group()
        if mark in ("[", "{"):
            level += 1
            deepest = max(deepest, level)
        elif mark in ("]", "}"):
            level -= 1
    return deepest


def parse(markdown: str, path: str, stored: bool = False):
    # ``stored`` is for the page that a write replaces. An earlier version accepted NaN and
    # infinity. The state of such a page, its protection and its verification, must stay
    # readable, or the page could never be repaired.
    try:
        size = len(markdown.encode())
    except UnicodeEncodeError:
        raise MaceError("VALIDATION_ERROR", "Page text is not valid Unicode.") from None
    if size > MAX_PAGE_BYTES:
        raise MaceError("LIMIT_EXCEEDED", "A page may contain at most 2 MiB.")
    folder = generated_folder(path)
    if folder is not None:
        raise MaceError(
            "VALIDATION_ERROR",
            f"The folder {folder} is named like a file that MACE writes; rename it to keep its pages.",
        )
    meta, body = {}, markdown
    if markdown.startswith("---\n") or markdown.startswith("---\r\n"):
        parts = re.split(r"^---\s*$", markdown, maxsplit=2, flags=re.M)
        if len(parts) != 3:
            raise MaceError("VALIDATION_ERROR", "Frontmatter needs a closing --- line.")
        try:
            # Disallow aliases to keep imported YAML trees bounded and acyclic.
            if any(isinstance(t, (yaml.AliasToken, yaml.AnchorToken)) for t in yaml.scan(parts[1])):
                raise ValueError("YAML aliases are unsupported")
            meta = yaml.safe_load(parts[1]) or {}
        except (yaml.YAMLError, ValueError, RecursionError):
            raise MaceError("VALIDATION_ERROR", "Invalid YAML frontmatter (aliases unsupported).") from None
        if not isinstance(meta, dict) or any(not isinstance(k, str) for k in meta):
            raise MaceError("VALIDATION_ERROR", "Frontmatter must be a string-keyed mapping.")
        # A stored page deeper than the limit (from before it) is still read for its protection, so
        # that the owner can replace it.
        if not stored and depth(meta) > MAX_FRONTMATTER_DEPTH:
            raise MaceError(
                "VALIDATION_ERROR",
                f"Frontmatter may nest at most {MAX_FRONTMATTER_DEPTH} levels of lists and mappings.",
            )
        body = parts[2].lstrip("\r\n")
    if not reserved(path) and (not isinstance(meta.get("type"), str) or not meta["type"].strip()):
        raise MaceError("VALIDATION_ERROR", "Concept frontmatter requires a non-empty type.")
    if reserved(path) and path != "index.md" and meta:
        raise MaceError("VALIDATION_ERROR", "Nested indexes and logs have no frontmatter.")
    for key in ("title", "description", "status", "resource"):
        if key in meta and not isinstance(meta[key], str):
            raise MaceError("VALIDATION_ERROR", f"{key} must be a string.")
    if "tags" in meta and (
        not isinstance(meta["tags"], list) or any(not isinstance(t, str) for t in meta["tags"])
    ):
        raise MaceError("VALIDATION_ERROR", "tags must be a list of strings.")
    if "mace" in meta and not isinstance(meta["mace"], dict):
        raise MaceError("VALIDATION_ERROR", "mace extension must be a mapping.")
    if "sources" in meta:
        if not isinstance(meta["sources"], list) or any(
            not isinstance(s, dict) or not isinstance(s.get("resource"), str) or not s["resource"]
            for s in meta["sources"]
        ):
            raise MaceError("VALIDATION_ERROR", "Each source needs a resource string.")
    if "generated" in meta and (
        not isinstance(meta["generated"], dict) or not isinstance(meta["generated"].get("by"), str)
    ):
        raise MaceError("VALIDATION_ERROR", "generated requires a by string.")
    verified = meta.get("verified", [])
    if isinstance(verified, dict):
        verified = [verified]
    if not isinstance(verified, list) or any(
        not isinstance(v, dict) or not isinstance(v.get("by"), str) for v in verified
    ):
        raise MaceError("VALIDATION_ERROR", "verified must contain verifier mappings.")
    try:
        # The index stores metadata as UTF-8 JSON, and readers receive it as JSON. Reject trees
        # that this cannot represent: date keys, NaN and infinity, and strings that are not
        # Unicode text. A YAML escape for a lone surrogate yields such a string from ASCII input.
        json.dumps(meta, default=str, ensure_ascii=False, allow_nan=stored).encode()
    except (TypeError, ValueError, RecursionError):
        raise MaceError(
            "VALIDATION_ERROR", "Frontmatter needs plain scalar keys, finite numbers, and valid Unicode text."
        ) from None
    return meta, body


def render(meta, body):
    # Only the end is trimmed. A first key may start with a character that Python counts as white
    # space, such as a no-break space; without it, it would be read back as another key.
    return "---\n" + yaml.safe_dump(meta, sort_keys=False, allow_unicode=True).rstrip() + "\n---\n\n" + body


def target_id(path: str, href: str):
    try:
        url = urlsplit(href)
    except ValueError:
        return None  # Not a URL the standard parser accepts, so not a bundle link.
    if url.scheme or url.netloc or not url.path:
        return None
    target = posixpath.normpath(
        unquote(url.path).lstrip("/")
        if url.path.startswith("/")
        else posixpath.join(posixpath.dirname(path), unquote(url.path))
    )
    return target[:-3] if target.endswith(".md") and not target.startswith("../") else None


def inline_links(body):
    """Yield (start, end, href) for each inline link ``[text](href "title")``. Images are skipped.

    One pass over the text. A single pattern for the whole link scans from each "[" to the end
    of the text when no "]" or ")" follows: quadratic time for text such as "[a](" repeated,
    and the indexer runs after the commit point.
    """
    limit = body.rfind(")") + 1  # Nothing after the last ")" can complete a link.
    position = floor = 0
    while True:
        pivot = body.find("](", position, limit)
        if pivot < 0:
            return
        # The text of a link holds no "]": it starts after the "]" before this one.
        start = body.find("[", max(floor, body.rfind("]", floor, pivot) + 1), pivot)
        while start > 0 and body[start - 1] == "!":
            start = body.find("[", start + 1, pivot)
        match = DESTINATION.match(body, pivot, limit) if start >= 0 else None
        if match:
            yield start, match.end(), match.group(1)
            position = floor = match.end()
        else:
            position = pivot + 2


def rewrite_links(body, replace):
    """Return the body with each inline link replaced by ``replace(link, href)``."""
    parts, position = [], 0
    for start, end, href in inline_links(body):
        parts += [body[position:start], replace(body[start:end], href)]
        position = end
    return "".join(parts) + body[position:]


def links(path, body, meta):
    hrefs = [href for _, _, href in inline_links(body)] + [s["resource"] for s in meta.get("sources", [])]
    return sorted({t for href in hrefs if (t := target_id(path, href)) is not None})


# The owner's own verification, recorded by MACE when the owner marks a page as verified.
OWNER_VERIFIER = "mace/owner"
VERIFICATION_STATES = ("verified", "stale", "unverified")


def verifications(meta):
    verified = meta.get("verified", [])
    return [verified] if isinstance(verified, dict) else list(verified or [])


def issued(entry):
    """A verification that MACE recorded itself, as opposed to one written into the frontmatter."""
    return entry.get("by", "").startswith("mace/")


def fingerprint(meta, body):
    """A digest of what a verification vouches for: the page without its verification and MACE state.

    Protection and other `mace` bookkeeping can change without changing what the page says, so
    they are left out, and tags count as normalized, so normalizing their spelling is no change.
    Any other change to the frontmatter or the body changes the fingerprint.
    """
    content = {k: v for k, v in meta.items() if k not in ("verified", "mace")}
    if isinstance(content.get("tags"), list):
        content["tags"] = normalize_tags(content["tags"])
    # Fingerprint the metadata in the form that the index stores: JSON, where every mapping key
    # is text. The indexer fingerprints the parsed YAML and readers fingerprint the stored copy,
    # and both must give the same digest. Sorting the keys of the parsed YAML itself raises for
    # a mapping that mixes key types ({1: a, b: c}), in the indexer and so after the commit
    # point, and it orders number keys differently from the stored copy.
    content = json.loads(json.dumps(content, default=str))
    data = json.dumps(content, sort_keys=True, ensure_ascii=False) + "\n" + body
    return hashlib.sha256(data.encode()).hexdigest()


def verification(meta, body):
    """The page's verification state: verified, stale (changed since verification) or unverified."""
    entries = verifications(meta)
    content = fingerprint(meta, body)
    current = [v for v in entries if issued(v) and v.get("content") == content]
    if current:
        latest = current[-1]
        return {"status": "verified", "by": latest["by"], "at": _text(latest.get("at")), "asserted": False}
    if meta.get("mace", {}).get("verification_stale") or any(issued(v) for v in entries):
        return {"status": "stale", "by": None, "at": None, "asserted": False}
    if entries:
        # Written into the frontmatter by hand or imported: kept as before, as an assertion.
        latest = entries[-1]
        return {"status": "verified", "by": latest["by"], "at": _text(latest.get("at")), "asserted": True}
    return {"status": "unverified", "by": None, "at": None, "asserted": False}


def _text(value):
    return None if value is None else str(value)


def expire_verification(meta, current=None):
    """A changed page's verification no longer holds: drop MACE-issued records and mark it stale.

    `current` is the metadata of the page being replaced; a writer that leaves the verification
    out of its new text still leaves the page stale, not unverified.
    """
    had = verifications(current or {}) or (current or {}).get("mace", {}).get("verification_stale")
    if "verified" not in meta and not had:
        return meta
    if "verified" in meta:
        meta["verified"] = [v for v in verifications(meta) if not issued(v)]
    meta.setdefault("mace", {})["verification_stale"] = True
    return meta


def imported_verification(markdown, path):
    """The page with MACE's verification records turned into assertions, for an imported bundle.

    Anyone can compute a record's content digest, so a record in a bundle proves nothing about
    who read the page. It is kept, as a claim of the bundle's author, and shown as asserted.
    """
    meta, body = parse(markdown, path)
    entries = verifications(meta)
    if not any(issued(v) for v in entries):
        return markdown
    meta["verified"] = [
        {**{k: x for k, x in v.items() if k != "content"}, "by": "imported:" + v["by"]} if issued(v) else v
        for v in entries
    ]
    return render(meta, body)


def mark_verified(meta, body, at):
    """Record the owner's verification of this exact content, replacing any earlier MACE record."""
    kept = [v for v in verifications(meta) if not issued(v)]
    meta["verified"] = kept + [{"by": OWNER_VERIFIER, "at": at, "content": fingerprint(meta, body)}]
    mace = meta.setdefault("mace", {})
    mace.pop("verification_stale", None)
    return meta


def relinked(before, before_body, meta, body):
    """MACE rewrote only links or tag labels (a move, merge or tag merge): carry a current verification over."""
    old, new = fingerprint(before, before_body), fingerprint(meta, body)
    for entry in verifications(meta):
        if issued(entry) and entry.get("content") == old:
            entry["content"] = new
    return meta


def deprecation(meta):
    """{reason, replaced_by, at, by} of a page marked out of date, or None."""
    if meta.get("status") != "deprecated":
        return None
    found = (meta.get("mace") or {}).get("deprecated")
    found = found if isinstance(found, dict) else {}
    return {
        "reason": found.get("reason") if isinstance(found.get("reason"), str) else "",
        "replaced_by": found.get("replaced_by") if isinstance(found.get("replaced_by"), str) else None,
        "at": _text(found.get("at")) if found.get("at") else None,
        "by": found.get("by") if isinstance(found.get("by"), str) else None,
    }


def set_deprecated(meta, deprecated, reason="", replaced_by=None, by=None, at=None):
    """Mark a page's metadata out of date, with why and the page that replaces it, or current again."""
    extension = meta.get("mace")
    if deprecated:
        meta["status"] = "deprecated"
        entry = {"reason": reason, "replaced_by": replaced_by, "at": at, "by": by}
        meta.setdefault("mace", {})["deprecated"] = {k: v for k, v in entry.items() if v}
    else:
        if meta.get("status") == "deprecated":
            meta.pop("status")
        if isinstance(extension, dict):
            extension.pop("deprecated", None)
            if not extension:
                meta.pop("mace")
    return meta


def warnings(meta, body=""):
    result = []
    state = verification(meta, body)
    if state["status"] == "unverified":
        result.append("Unverified content")
    elif state["asserted"]:
        result.append("Verification is asserted provenance, not authenticated identity")
    old = deprecation(meta)
    if old:
        text = "Out of date"
        if old["replaced_by"]:
            text += f": replaced by {old['replaced_by']}"
        result.append(text + (f" ({old['reason']})" if old["reason"] else ""))
    elif meta.get("status", "stable") != "stable":
        result.append(f"Lifecycle: {meta['status']}")
    if state["status"] == "stale":
        result.append("Verification predates a content change")
    if meta.get("stale_after"):
        from .util import now

        if str(meta["stale_after"]) <= now():
            result.append("Content is past its freshness date")
    return result


# A link to a page of another project: mace://<project-id>/<concept-id>, optionally with .md and a #fragment.
CROSS_SCHEME = "mace"
_PROJECT_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def cross_target(href):
    """(project ID, concept ID) of a mace:// link, or None for any other link."""
    try:
        url = urlsplit(href)
    except ValueError:
        return None
    if url.scheme != CROSS_SCHEME or not _PROJECT_ID.match(url.netloc or ""):
        return None
    path = unquote(url.path).strip("/")
    if path.endswith(".md"):
        path = path[:-3]
    if not path or posixpath.normpath(path) != path or path.startswith(".") or "//" in path:
        return None
    return url.netloc, path


def cross_link(project_id, concept_id, fragment=""):
    return f"{CROSS_SCHEME}://{project_id}/{concept_id}" + (f"#{fragment}" if fragment else "")


def cross_links(body):
    """Every distinct (project ID, concept ID) that the body links to with mace:// links."""
    return sorted({t for _, _, href in inline_links(body) if (t := cross_target(href)) is not None})


def redirect_cross(body, project_id, redirects):
    """Point mace:// links at moved or retired pages of `project_id` to their new IDs."""
    if not redirects:
        return body

    def replace(link, href):
        target = cross_target(href)
        if not target or target[0] != project_id or target[1] not in redirects:
            return link
        fragment = href.split("#", 1)[1] if "#" in href else ""
        return link.replace(href, cross_link(project_id, redirects[target[1]], fragment))

    return rewrite_links(body, replace)


def redirect(concept_id, body, redirects):
    """Point links in a page body at retired pages to the pages they merged into."""
    if not redirects:
        return body

    def replace(link, href):
        target = target_id(concept_id + ".md", href)
        if target not in redirects:
            return link
        suffix = "#" + href.split("#", 1)[1] if "#" in href else ""
        return link.replace(href, "/" + redirects[target] + ".md" + suffix)

    return rewrite_links(body, replace)


MAX_TAGS, MAX_TAG_LENGTH = 64, 64


def _spell(tag):
    tag = re.sub(r"[\s_]+", "-", tag.strip().lstrip("#").strip().lower())
    return re.sub(r"-{2,}", "-", tag).strip("-")


def normalize_tag(tag):
    """One spelling per tag: lowercase, hyphens for spaces and underscores, no leading '#'.

    Longer tags are cut to MAX_TAG_LENGTH characters: writers are refused them (check_tags), and
    imported or hand-edited pages are bounded this way.
    """
    return _spell(tag)[:MAX_TAG_LENGTH].strip("-")


def normalize_tags(tags):
    """Normalized tags in their first order, without empty tags or duplicates, at most MAX_TAGS."""
    return list(dict.fromkeys(t for t in (normalize_tag(tag) for tag in tags) if t))[:MAX_TAGS]


def check_tags(meta):
    """Refuse a write with more tags, or longer tags, than a page keeps."""
    spelled = list(dict.fromkeys(t for t in (_spell(tag) for tag in meta.get("tags") or []) if t))
    if len(spelled) > MAX_TAGS:
        raise MaceError("VALIDATION_ERROR", f"A page may carry at most {MAX_TAGS} tags.")
    if any(len(t) > MAX_TAG_LENGTH for t in spelled):
        raise MaceError("VALIDATION_ERROR", f"A tag may be at most {MAX_TAG_LENGTH} characters long.")


def normalize_page(markdown, path):
    """The page with normalized tags. Pages whose tags are already normalized come back unchanged."""
    meta, body = parse(markdown, path)
    if "tags" not in meta or meta["tags"] == normalize_tags(meta["tags"]):
        return markdown
    meta["tags"] = normalize_tags(meta["tags"])
    return render(meta, body)


# Support flags: which content blocks of a page cite evidence. Deterministic, no model.
SUPPORT_STATES = ("supported", "partial", "unsupported")
FOOTNOTE_REF = re.compile(r"\[\^([^\]\[\n]+)\](?!:)")
FOOTNOTE_DEF = re.compile(r"^ {0,3}\[\^([^\]\[\n]+)\]:(.*)$")
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
ATX_HEADING = re.compile(r"^ {0,3}#{1,6}(\s|$)")
SETEXT = re.compile(r"^ {0,3}(=+|-+)\s*$")
RULE = re.compile(r"^ {0,3}([-*_])(\s*\1){2,}\s*$")
LIST_ITEM = re.compile(r"^\s*([-*+]|\d{1,9}[.)])(\s+|$)")
# One cell of a table's separator row. The row is read cell by cell (table_separator): one pattern
# for the whole row tries every way to divide a run of spaces between its optional parts, which
# takes quadratic time on a line such as "|-" followed by spaces and a letter.
SEPARATOR_CELL = re.compile(r":?-+:?")
SEPARATOR_CHARACTERS = re.compile(r"[\s|:-]*")  # All that a separator row is made of; it holds a dash too.
REFERENCE_ID = re.compile(r"references/([^/\s)\]]+)/")
# Autolinks and wikilinks. Inline links and images are found with inline_links, in one pass. Each
# class excludes the character that opens the next match, so no pattern scans to the end of a line
# from every opening character.
OTHER_LINKS = re.compile(r"<[a-z][a-z0-9+.-]*:[^<>\s]*>|\[\[[^\[\]\n]*\]\]", re.I)
NAVIGATION = re.compile(r"^(see( also)?|related( pages)?|more|next|previous|back( to)?)?$")
EXCERPT_CHARS = 120


def table_separator(line):
    """Whether a line is the separator row of a table: cells of dashes, each with optional colons.

    A pipe may open the row and a pipe may close it, and spaces may surround each cell. One pass.
    """
    if "-" not in line or not SEPARATOR_CHARACTERS.fullmatch(line):
        return False  # Most rows of a table hold other characters: they are answered without a split.
    cells = [cell.strip() for cell in line.split("|")]
    if len(cells) > 1 and not cells[0]:
        del cells[0]  # The row opens with a pipe.
    if len(cells) > 1 and not cells[-1]:
        del cells[-1]  # The row closes with a pipe.
    return all(SEPARATOR_CELL.fullmatch(cell) for cell in cells)


def content_blocks(body):
    """The content blocks of a page body: [(first line, last line, text)], lines 1-based in the body.

    Paragraphs, list items, table rows and blockquote paragraphs. Headings, code (fenced or
    indented), footnote definitions, horizontal rules, HTML comments, table headers and blocks that
    are only links or images are left out.
    """
    lines = body.split("\n")
    blocks, current = [], None  # current: [kind, start, end, [texts]]
    fence = None
    comment = in_footnote = False
    previous_blank, last_kind = True, None
    below = (0, False)  # The line under the last row and whether it is a separator row: tested once.

    def close():
        nonlocal current
        if current is not None:
            blocks.append(current)
            last = current
            current = None
            return last
        return None

    for number, raw in enumerate(lines, 1):
        line = raw.rstrip("\r")
        stripped = line.strip()
        if fence:
            if re.match(r"^ {0,3}" + re.escape(fence[0]) + "{" + str(len(fence)) + r",}\s*$", line):
                fence = None
            continue
        if comment:
            if "-->" in line:
                comment = False
            previous_blank = False
            continue
        if not stripped:
            close()
            previous_blank = True
            continue
        if match := FENCE.match(line):
            close()
            fence, previous_blank, last_kind = match.group(1), False, "code"
            continue
        if stripped.startswith("<!--"):
            close()
            comment = "-->" not in stripped[4:]
            previous_blank, last_kind = False, "comment"
            continue
        indented = line.startswith(("    ", "\t"))
        if in_footnote and (not previous_blank or indented):
            previous_blank = False
            continue  # A footnote definition and its continuation lines.
        in_footnote = False
        if FOOTNOTE_DEF.match(line):
            close()
            in_footnote, previous_blank, last_kind = True, False, "footnote"
            continue
        if indented and current is None and (last_kind == "code" or (previous_blank and last_kind != "item")):
            close()
            previous_blank, last_kind = False, "code"
            continue  # Indented code.
        if ATX_HEADING.match(line):
            close()
            previous_blank, last_kind = False, "heading"
            continue
        if current is not None and current[0] == "paragraph" and SETEXT.match(line):
            current = None  # The paragraph was a setext heading.
            previous_blank, last_kind = False, "heading"
            continue
        if RULE.match(line):
            close()
            previous_blank, last_kind = False, "rule"
            continue
        if stripped.startswith(">"):
            text = re.sub(r"^(\s*>\s?)+", "", line).strip()
            if not text:
                close()
            elif current is not None and current[0] == "quote":
                current[2] = number
                current[3].append(text)  # In place: a copy of the lines for each line is quadratic.
            else:
                close()
                current = ["quote", number, number, [text]]
            previous_blank, last_kind = False, "quote"
            continue
        if stripped.startswith("|"):
            close()
            following = lines[number].rstrip("\r") if number < len(lines) else ""
            separator = below[1] if below[0] == number else table_separator(stripped)
            if not separator:
                below = (number + 1, table_separator(following.strip()))
                if not (below[1] and following.strip().startswith(("|", ":", "-"))):
                    blocks.append(["row", number, number, [stripped]])
            previous_blank, last_kind = False, "row"
            continue
        if LIST_ITEM.match(line):
            close()
            current = ["item", number, number, [LIST_ITEM.sub("", line, count=1).strip()]]
            previous_blank, last_kind = False, "item"
            continue
        if current is not None and current[0] in ("paragraph", "item") and not previous_blank:
            current[2] = number
            current[3].append(stripped)
        else:
            close()
            # A paragraph inside a list item, after a blank line, is a block of its own.
            current = ["paragraph", number, number, [stripped]]
            if not indented:
                last_kind = "paragraph"
        previous_blank = False
    close()
    result = []
    for _, start, end, texts in blocks:
        text = " ".join(t for t in texts if t)
        rest = without_links(FOOTNOTE_REF.sub(" ", text))
        if not re.search(r"\w", rest):
            continue
        words = " ".join(re.findall(r"\w+", rest.lower()))
        if NAVIGATION.match(words) and rest != text:
            continue
        result.append((start, end, text))
    return result


def without_links(text):
    """The text with its links and images removed: images are read as links, in one pass."""
    return OTHER_LINKS.sub(" ", rewrite_links(text.replace("![", " ["), lambda link, href: " "))


def footnote_definitions(body):
    """{label: definition text} for the footnote definitions of a body."""
    return {m.group(1): m.group(2) for line in body.split("\n") if (m := FOOTNOTE_DEF.match(line))}


def support(body, snapshot_ids=()):
    """(status, uncited blocks) of a page body; each uncited block is (start line, end line, text).

    A block is cited when it has a footnote reference with a matching definition that does not
    point to a page snapshot: a snapshot is what a page said, not evidence for it.
    """
    snapshots = set(snapshot_ids)
    # Each definition is read once, not once for every reference to it.
    evidence = {
        label
        for label, definition in footnote_definitions(body).items()
        if label not in snapshots and not any(sid in snapshots for sid in REFERENCE_ID.findall(definition))
    }
    blocks = content_blocks(body)
    uncited = [b for b in blocks if not any(label in evidence for label in FOOTNOTE_REF.findall(b[2]))]
    if not uncited:
        status = "supported"
    elif len(uncited) == len(blocks):
        status = "unsupported"
    else:
        status = "partial"
    return status, uncited


def uncited_ranges(markdown, body, snapshot_ids=()):
    """Uncited blocks as {start_line, end_line, excerpt}, with lines counted in the full Markdown."""
    offset = markdown[: len(markdown) - len(body)].count("\n") if markdown.endswith(body) else 0
    _, uncited = support(body, snapshot_ids)
    return [
        {
            "start_line": start + offset,
            "end_line": end + offset,
            "excerpt": text if len(text) <= EXCERPT_CHARS else text[: EXCERPT_CHARS - 1] + "\u2026",
        }
        for start, end, text in uncited
    ]


def reference(title, description, source, text):
    """A captured source version's reference page: typed metadata, a download link, and the text."""
    return render(
        {"type": "Reference", "title": title, "description": description, "mace": {"source": source}},
        f"[Download original](/assets/{source['id']}/{source['hash']}.bin)\n\n" + text,
    )
