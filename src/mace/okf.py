import json
import posixpath
import re
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit

import yaml

from .errors import MaceError

MAX_PAGE_BYTES = 2 * 1024 * 1024
LINK = re.compile(r"(?<!!)\[[^\]]*\]\(([^\s)]+)(?:\s+[^)]*)?\)")


def reserved(path):
    return PurePosixPath(path).name in {"index.md", "log.md"}


def parse(markdown: str, path: str):
    if len(markdown.encode()) > MAX_PAGE_BYTES:
        raise MaceError("LIMIT_EXCEEDED", "A page may contain at most 2 MiB.")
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
        # The index stores metadata as JSON. Reject trees it cannot represent (for example date keys).
        json.dumps(meta, default=str)
    except (TypeError, ValueError, RecursionError):
        raise MaceError("VALIDATION_ERROR", "Frontmatter mappings need plain scalar keys.") from None
    return meta, body


def render(meta, body):
    return "---\n" + yaml.safe_dump(meta, sort_keys=False, allow_unicode=True).strip() + "\n---\n\n" + body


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


def links(path, body, meta):
    hrefs = LINK.findall(body) + [s["resource"] for s in meta.get("sources", [])]
    return sorted({t for href in hrefs if (t := target_id(path, href)) is not None})


def warnings(meta):
    result = []
    verified = meta.get("verified", [])
    if isinstance(verified, dict):
        verified = [verified]
    if not verified:
        result.append("Unverified content")
    else:
        result.append("Verification is asserted provenance, not authenticated identity")
    if meta.get("status", "stable") != "stable":
        result.append(f"Lifecycle: {meta['status']}")
    if meta.get("mace", {}).get("verification_stale"):
        result.append("Verification predates a content change")
    if meta.get("stale_after"):
        from .util import now

        if str(meta["stale_after"]) <= now():
            result.append("Content is past its freshness date")
    return result
