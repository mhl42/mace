"""Partial page edits and partial reads.

A section is a heading and everything under it, up to the next heading of the same or a higher
level. It is named by its heading text, or by a heading path such as "Setup > Install" when the
same heading appears more than once. Lines are counted from 1 in the full Markdown, front
matter included, as read_page's uncited ranges are. Headings inside code fences do not count.
"""

import difflib
import re
from itertools import accumulate

import yaml

from .errors import MaceError
from .okf import MAX_PAGE_BYTES
from .util import token_count

MAX_OPERATIONS = 50
# The most characters an operation may add or leave: twice the bytes a page holds. The write
# checks the page limit itself, in bytes, on the final text. Between operations a text may pass
# that limit and come back under it; it may not grow without bound.
MAX_TEXT = 2 * MAX_PAGE_BYTES
# A lines value is a range such as 40-80. The longest that read_page itself hands out, as
# next_lines of a page of 2 MiB, has 15 characters.
MAX_LINES_LENGTH = 64
# The most lines difflib may visit to count what a patch added and removed. A patch that changes
# lines here and there visits about the lines of the page once for each changed line: 50 lines of
# a page of 50,000 lines, 2.5 million. Three million take less than a second.
MAX_DIFF_STEPS = 3_000_000
# The characters of each heading that a heading path shows in an outline or an error, and the mark
# that ends a heading cut there. Each heading under a long heading would repeat all of it in its path.
MAX_PATH_PART = 200
CUT = "…"
FRONT_MATTER_KEYS = ("title", "description", "tags", "status", "sources", "type")
# The white space that yaml writes as it is at the end of a text. A text that ends in other white
# space is quoted, so only a text that ends in one of these can lose its end to strip().
PLAIN_SPACES = "".join(map(chr, (0xA0, 0x1680, *range(0x2000, 0x200B), 0x202F, 0x205F, 0x3000)))
OPERATIONS = (
    "replace",
    "insert_before",
    "insert_after",
    "append",
    "prepend",
    "replace_section",
    "set_front_matter",
)
FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
# Group 2 is all the text after the opening #s. outline takes a closing run of #s off it: a
# pattern that does so tries each start in a long run of spaces again.
HEADING = re.compile(r"^\s{0,3}(#{1,6})[ \t]+(.*)$")
FRONT = re.compile(r"\A---[ \t]*\r?\n.*?^---[ \t]*(?:\r?\n|\Z)", re.S | re.M)


def split(markdown):
    """The front matter block, as written, and the body after it."""
    match = FRONT.match(markdown)
    return (markdown[: match.end()], markdown[match.end() :]) if match else ("", markdown)


def _fences(lines):
    """For each line, whether it is part of a code fence, and whether a fence is open after it."""
    inside, marker, part, open_after = False, "", [], []
    for line in lines:
        match = FENCE.match(line)
        if match and not inside:
            inside, marker = True, match.group(1)
            part.append(True)
        elif match and inside and match.group(1)[0] == marker[0] and len(match.group(1)) >= len(marker):
            inside = bool(line.strip()[len(match.group(1)) :])
            part.append(True)
        else:
            part.append(inside)
        open_after.append(inside)
    return part, open_after


def _key(text):
    return " ".join(text.split()).casefold()


def outline(markdown):
    """Headings with their level, path and line range (start_line is the heading line)."""
    front, _ = split(markdown)
    offset = front.count("\n")
    lines = markdown.split("\n")
    fenced, _ = _fences(lines)
    headings, stack = [], []
    for index in range(offset, len(lines)):
        match = None if fenced[index] else HEADING.match(lines[index])
        if not match:
            continue
        level, text = len(match.group(1)), match.group(2).rstrip(" \t")
        # A closing run of #s is not part of the text when a space or a tab comes before it.
        closed = text.rstrip("#")
        text = (closed if closed.endswith((" ", "\t")) else text).strip()
        while stack and stack[-1]["level"] >= level:
            # A section ends on the line before the next heading of its level or a higher one.
            stack.pop()["end_line"] = index
        heading = {
            "level": level,
            "text": text,
            "path": [h["text"] for h in stack] + [text],
            "start_line": index + 1,
        }
        headings.append(heading)
        stack.append(heading)
    last = len(lines) - (1 if lines and lines[-1] == "" else 0)
    for heading in stack:
        heading["end_line"] = max(last, heading["start_line"])
    return headings


def find_section(markdown, section, operation=None):
    """The one heading that section names, by its text or the end of its heading path."""
    parts = [part.strip() for part in section.split(">") if part.strip()]
    if not parts:
        raise MaceError("VALIDATION_ERROR", "Name a section by its heading text.", **_at(operation))
    headings = outline(markdown)
    # Paths compare as numbers, one for each heading key, and each heading is read once. A path holds
    # the text of every heading above, so reading it again for each heading would take time that
    # grows with the length of a long heading times the number of headings under it. A part that a
    # shown path cut names each heading that starts with what it shows.
    numbers = {}
    cut = [len(part) == MAX_PATH_PART + len(CUT) and part.endswith(CUT) for part in parts]
    wanted = [
        _key(part[: -len(CUT)]) if is_cut else numbers.setdefault(_key(part), len(numbers))
        for part, is_cut in zip(parts, cut, strict=True)
    ]
    found, stack = [], []
    for heading in headings:
        while stack and stack[-1][0] >= heading["level"]:
            stack.pop()
        key = _key(heading["text"])
        stack.append((heading["level"], numbers.setdefault(key, len(numbers)), key))
        end = stack[-len(wanted) :]
        if len(end) == len(wanted) and all(
            have.startswith(part) if is_cut else number == part
            for part, is_cut, (_, number, have) in zip(wanted, cut, end, strict=True)
        ):
            found.append(heading)
    if not found:
        raise MaceError(
            "SECTION_NOT_FOUND",
            f"No section is headed {section!r}.",
            404,
            sections=[_shown(h) for h in headings[:100]],
            **_at(operation),
        )
    if len(found) > 1:
        raise MaceError(
            "PATCH_AMBIGUOUS",
            f"{len(found)} sections are headed {section!r}: name it by its heading path.",
            409,
            sections=[_shown(h) for h in found],
            **_at(operation),
        )
    return found[0]


def _shown(heading):
    """The heading path as text: a heading longer than MAX_PATH_PART characters is cut there, with CUT."""
    return " > ".join(
        part if len(part) <= MAX_PATH_PART else part[:MAX_PATH_PART] + CUT for part in heading["path"]
    )


def _at(operation):
    return {} if operation is None else {"operation": operation}


def _fits(size, operation):
    """Refuse an operation before it builds or splits a text of more than MAX_TEXT characters."""
    if size > MAX_TEXT:
        raise MaceError("LIMIT_EXCEEDED", "A page may contain at most 2 MiB.", **_at(operation))


def _block(text, operation):
    if not isinstance(text, str) or not text.strip():
        raise MaceError("VALIDATION_ERROR", "This operation needs text.", **_at(operation))
    text = text.strip("\n")
    _fits(len(text), operation)
    return text.split("\n")


def _insert(lines, at, block):
    """Insert block at index at, keeping a blank line on each side of it."""
    before = [""] if at > 0 and lines[at - 1].strip() else []
    after = [""] if at < len(lines) and lines[at].strip() else []
    return lines[:at] + before + block + after + lines[at:]


def _set_front_matter(markdown, values, operation):
    if not isinstance(values, dict) or not values:
        raise MaceError("VALIDATION_ERROR", "set_front_matter needs front_matter values.", **_at(operation))
    unknown = sorted(set(values) - set(FRONT_MATTER_KEYS))
    if unknown:
        raise MaceError(
            "VALIDATION_ERROR",
            f"set_front_matter can change only {', '.join(FRONT_MATTER_KEYS)}; not {', '.join(unknown)}.",
            **_at(operation),
        )
    if "title" in values and not values["title"]:
        raise MaceError("VALIDATION_ERROR", "A page keeps a title.", **_at(operation))
    front, body = split(markdown)
    try:
        meta = yaml.safe_load(front.strip().strip("-")) if front else {}
    except yaml.YAMLError:
        raise MaceError("VALIDATION_ERROR", "The page's front matter is not valid YAML.") from None
    meta = dict(meta or {})
    # yaml writes every text of the values in full, and only white space at the end of what it
    # writes is taken off: refuse a page that cannot fit before writing it.
    _fits(len(body) + _texts({key: value for key, value in values.items() if value is not None}), operation)
    for key, value in values.items():
        if value is None:
            meta.pop(key, None)
        else:
            meta[key] = value
    dumped = yaml.safe_dump(meta, sort_keys=False, allow_unicode=True).rstrip()
    if not body.startswith("\n"):
        body = "\n" + body
    return "---\n" + dumped + "\n---\n" + body


def _texts(value):
    """The characters of the texts in value, keys included, less the longest white space at the end
    of a text whose last character is one of PLAIN_SPACES: strip() can take that much off the end of
    the last text that yaml writes, and nothing off the others."""
    size, end, todo = 0, 0, [value]
    while todo:
        item = todo.pop()
        # Every key, value and list item costs yaml at least a separator such as "- " or ": ",
        # so a long list of empty texts or small numbers is counted before yaml writes it.
        size += 2
        if isinstance(item, bool) or item is None:
            size += 4
        elif isinstance(item, int):
            size += item.bit_length() // 3 + 1
        elif isinstance(item, float):
            size += 24
        if isinstance(item, str):
            size += len(item)
            if item and item[-1] in PLAIN_SPACES:
                end = max(end, len(item) - len(item.rstrip()))
        elif isinstance(item, dict):
            todo += [*item, *item.values()]
        elif isinstance(item, list):
            todo += item
    return size - end


def _apply_one(markdown, op, index):
    kind = op.get("op")
    if kind not in OPERATIONS:
        raise MaceError("VALIDATION_ERROR", f"Unknown operation {kind!r}.", operation=index)
    if kind == "set_front_matter":
        return _set_front_matter(markdown, op.get("front_matter"), index)
    front, body = split(markdown)
    if kind == "replace":
        old, new, count = op.get("old_text"), op.get("text"), op.get("count") or 1
        if not isinstance(old, str) or not old:
            raise MaceError("VALIDATION_ERROR", "replace needs old_text.", operation=index)
        if not isinstance(new, str):
            raise MaceError("VALIDATION_ERROR", "replace needs text (empty to delete).", operation=index)
        found = body.count(old)
        if found == 0:
            raise MaceError(
                "PATCH_NO_MATCH",
                "old_text is not in the page body; read the page again.",
                409,
                operation=index,
            )
        if found != count:
            raise MaceError(
                "PATCH_AMBIGUOUS",
                f"old_text occurs {found} times, not {count}: add surrounding text, or set count.",
                409,
                operation=index,
                occurrences=found,
            )
        _fits(len(markdown) + found * (len(new) - len(old)), index)
        return front + body.replace(old, new)
    lines = markdown.split("\n")
    section = op.get("section")
    if kind in ("insert_before", "insert_after", "replace_section") and not section:
        raise MaceError("VALIDATION_ERROR", f"{kind} needs a section.", operation=index)
    target = find_section(markdown, section, index) if section else None
    block = _block(op.get("text"), index) if kind != "replace_section" else None
    if kind == "replace_section":
        text = op.get("text")
        if not isinstance(text, str):
            raise MaceError(
                "VALIDATION_ERROR", "replace_section needs text (empty to clear).", operation=index
            )
        start, end = target["start_line"], target["end_line"]  # start is the heading line, kept
        inner = [""] + _block(text, index) + [""] if text.strip() else [""]
        lines = lines[:start] + inner + lines[end:]
    elif kind == "insert_before":
        lines = _insert(lines, target["start_line"] - 1, block)
    elif kind == "insert_after":
        lines = _insert(lines, _content_end(lines, target["end_line"]), block)
    elif kind == "append":
        end = _content_end(lines, target["end_line"] if target else len(lines))
        lines = _insert(lines, end, block)
    else:  # prepend
        lines = _insert(lines, target["start_line"] if target else front.count("\n") + _leading(body), block)
    result = "\n".join(lines).rstrip("\n")
    return result + "\n" if markdown.endswith("\n") else result


def _content_end(lines, end):
    """The index just after the last non-blank line at or before line end."""
    while end > 0 and not lines[end - 1].strip():
        end -= 1
    return end


def _leading(body):
    return len(body) - len(body.lstrip("\n"))


def apply(markdown, operations):
    """Apply operations in order. All of them apply, or a MaceError names the one that failed."""
    if not isinstance(operations, list) or not operations:
        raise MaceError("VALIDATION_ERROR", "Send at least one operation.")
    if len(operations) > MAX_OPERATIONS:
        raise MaceError("LIMIT_EXCEEDED", f"Send at most {MAX_OPERATIONS} operations at once.")
    result = markdown
    for index, op in enumerate(operations):
        result = _apply_one(result, dict(op), index)
        _fits(len(result), index)
    if result == markdown:
        raise MaceError("VALIDATION_ERROR", "The patch changes nothing.")
    return result


class _TooLong(Exception):
    """Comparing two texts line by line would visit more than MAX_DIFF_STEPS lines."""


class _Matcher(difflib.SequenceMatcher):
    """difflib's matcher of two lists of lines, which stops when its work passes MAX_DIFF_STEPS.

    It looks for the longest run of lines that a and b share, then looks on each side of that
    run in the same way. One search visits each line of its part of a and, for each, every place
    in b that holds the same line. On texts that share many lines and no long run, the searches
    add up to the square of the length and more, and they hold the interpreter lock.
    """

    def __init__(self, a, b):
        super().__init__(None, a, b)
        self.left = MAX_DIFF_STEPS
        # visits[i]: what a search of a[:i] visits: each of its lines, and each place in b that holds it.
        self.visits = list(accumulate((1 + len(self.b2j.get(line, ())) for line in a), initial=0))

    def find_longest_match(self, alo=0, ahi=None, blo=0, bhi=None):
        ahi = len(self.a) if ahi is None else ahi
        self.left -= self.visits[ahi] - self.visits[alo]
        if self.left < 0:
            raise _TooLong
        return super().find_longest_match(alo, ahi, blo, bhi)


def changes(before, after):
    """The lines a patch added and removed, as a line by line comparison of the page shows them.

    When that comparison would take too long, every line from the first changed one to the last
    counts as removed and as added: an upper bound.
    """
    a, b = before.split("\n"), after.split("\n")
    try:
        opcodes = _Matcher(a, b).get_opcodes()
    except _TooLong:
        most = min(len(a), len(b))
        start = next((i for i in range(most) if a[i] != b[i]), most)
        end = next((i for i in range(most - start) if a[-1 - i] != b[-1 - i]), most - start)
        return {"lines_added": len(b) - start - end, "lines_removed": len(a) - start - end}
    added = removed = 0
    for tag, i1, i2, j1, j2 in opcodes:
        if tag != "equal":
            # Counted as from the unified diff that was read here before. There, a removed line
            # that begins with -- and an added line that begins with ++ looked like the header
            # of the diff and did not count.
            removed += sum(not line.startswith("--") for line in a[i1:i2])
            added += sum(not line.startswith("++") for line in b[j1:j2])
    return {"lines_added": added, "lines_removed": removed}


def _lines(spec, total):
    # A longer value is refused unread: on a long run of spaces the pattern tries every way to
    # divide it, and a number of any length would go to int().
    short = len(spec or "") <= MAX_LINES_LENGTH
    match = short and re.fullmatch(r"\s*(\d+)\s*(?:-\s*(\d*)\s*)?", spec or "")
    if not match:
        raise MaceError("VALIDATION_ERROR", "lines takes a range such as 40-80, or 40- for the rest.")
    start = int(match.group(1))
    end = int(match.group(2)) if match.group(2) else (total if "-" in spec else start)
    if not 1 <= start <= end or start > total:
        raise MaceError("VALIDATION_ERROR", f"The page has {total} lines.", total_lines=total)
    return start, min(end, total)


def _cut(lines, start, end, budget):
    """The last line to return so the part fits budget, never inside a code fence or a table."""
    _, open_after = _fences(lines)

    def table(number):
        return 1 <= number <= len(lines) and lines[number - 1].lstrip().startswith("|")

    used, safe, last = 0, None, None
    for number in range(start, end + 1):
        used += token_count(lines[number - 1]) + 1
        if used > budget:
            break
        last = number
        if not open_after[number - 1] and not (table(number) and table(number + 1)):
            safe = number
    if last == end:
        return end
    return safe if safe is not None else (last if last is not None else start)


def part(markdown, section=None, lines=None, max_tokens=None, outline_only=False):
    """Part of a page: its text, line range and outline. None when no part was asked for."""
    if not (section or lines or max_tokens or outline_only):
        return None
    if section and lines:
        raise MaceError("VALIDATION_ERROR", "Ask for a section or for lines, not both.")
    all_lines = markdown.split("\n")
    total = len(all_lines) - (1 if all_lines and all_lines[-1] == "" else 0)
    headings = outline(markdown)
    result = {
        "outline": [
            {k: h[k] for k in ("level", "text", "start_line", "end_line")} | {"path": _shown(h)}
            for h in headings
        ],
        "total_lines": total,
    }
    if outline_only:
        return {**result, "text": "", "start_line": 0, "end_line": 0, "truncated": False}
    if section:
        heading = find_section(markdown, section)
        start, end = heading["start_line"], heading["end_line"]
        result["section"] = " > ".join(heading["path"])
    elif lines:
        start, end = _lines(lines, total)
    else:
        start, end = 1, total
    stop = _cut(all_lines, start, end, max_tokens) if max_tokens else end
    text = "\n".join(all_lines[start - 1 : stop])
    result.update(text=text, start_line=start, end_line=stop, truncated=stop < end)
    if stop < end:
        result["next_lines"] = f"{stop + 1}-{end}"
    return result
