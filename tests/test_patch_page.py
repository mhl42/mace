"""Partial page edits (patch_page) and partial reads (read_page with section, lines, max_tokens)."""

import difflib
import random
import re

import pytest
from test_agent_security import connect, pages, review, setup  # noqa: F401  (the fixture)
from test_links import completes

from mace import okf, patch
from mace.auth import OWNER
from mace.errors import MaceError

PAGE = """---
type: Concept
title: Setup
tags: [ops]
sources:
- resource: https://example.com/setup
---

# Setup

Intro.

## Install

Run the installer.

```bash
# not a heading
make install
```

## Usage

Use it.

| a | b |
|---|---|
| 1 | 2 |

## Notes

### Install

Old notes on installing.
"""


def apply(*operations, markdown=PAGE):
    return patch.apply(markdown, list(operations))


def error(*operations, markdown=PAGE):
    with pytest.raises(MaceError) as raised:
        patch.apply(markdown, list(operations))
    return raised.value


def test_the_outline_skips_headings_in_code_and_counts_lines_in_the_full_markdown():
    headings = {" > ".join(h["path"]): (h["start_line"], h["end_line"]) for h in patch.outline(PAGE)}
    assert list(headings) == [
        "Setup",
        "Setup > Install",
        "Setup > Usage",
        "Setup > Notes",
        "Setup > Notes > Install",
    ]
    lines = PAGE.split("\n")
    assert lines[headings["Setup > Usage"][0] - 1] == "## Usage"
    assert headings["Setup"][1] == len(lines) - 1  # the whole page, without the final newline


def test_each_operation_changes_only_its_place():
    assert "Introduction." in apply({"op": "replace", "old_text": "Intro.", "text": "Introduction."})
    appended = apply({"op": "append", "section": "Setup > Install", "text": "Then restart."})
    assert "make install\n```\n\nThen restart.\n\n## Usage" in appended
    before = apply({"op": "insert_before", "section": "Usage", "text": "## Configure\n\nSet a key."})
    assert "```\n\n## Configure\n\nSet a key.\n\n## Usage" in before
    after = apply({"op": "insert_after", "section": "Usage", "text": "See also Notes."})
    assert "| 1 | 2 |\n\nSee also Notes.\n\n## Notes" in after
    replaced = apply({"op": "replace_section", "section": "Usage", "text": "Use it daily."})
    assert "## Usage\n\nUse it daily.\n\n## Notes" in replaced and "| a | b |" not in replaced
    first = apply({"op": "prepend", "text": "> Draft."})
    assert first.split("---\n", 2)[2].startswith("\n> Draft.\n\n# Setup")
    last = apply({"op": "append", "text": "The end."})
    assert last.endswith("Old notes on installing.\n\nThe end.\n")
    # Everything outside the change stays byte for byte, front matter included.
    assert replaced.startswith(PAGE[: PAGE.index("## Usage")])
    assert replaced.endswith(PAGE[PAGE.index("## Notes") :])


def test_front_matter_changes_only_the_fields_named():
    changed = apply({"op": "set_front_matter", "front_matter": {"tags": ["ops", "setup"], "status": None}})
    meta = patch.split(changed)[0]
    assert "- setup" in meta and "title: Setup" in meta and "https://example.com/setup" in meta
    assert patch.split(changed)[1] == patch.split(PAGE)[1]
    assert error({"op": "set_front_matter", "front_matter": {"mace": {}}}).code == "VALIDATION_ERROR"
    assert error({"op": "set_front_matter", "front_matter": {"title": ""}}).code == "VALIDATION_ERROR"


def test_refusals_name_the_operation_and_apply_nothing():
    missing = error({"op": "append", "text": "x"}, {"op": "replace", "old_text": "Nowhere", "text": "y"})
    assert (missing.code, missing.details["operation"]) == ("PATCH_NO_MATCH", 1)
    twice = error({"op": "replace", "old_text": "Install", "text": "Set up"})
    assert twice.code == "PATCH_AMBIGUOUS" and twice.details["occurrences"] == 2
    assert "Set up" in apply({"op": "replace", "old_text": "Install", "text": "Set up", "count": 2})
    repeated = error({"op": "append", "section": "Install", "text": "x"})
    assert repeated.code == "PATCH_AMBIGUOUS"
    assert repeated.details["sections"] == ["Setup > Install", "Setup > Notes > Install"]
    unknown = error({"op": "replace_section", "section": "Nope", "text": "x"})
    assert unknown.code == "SECTION_NOT_FOUND" and "Setup > Usage" in unknown.details["sections"]
    assert error({"op": "append", "text": "  "}).code == "VALIDATION_ERROR"
    assert error({"op": "replace", "old_text": "Intro.", "text": "Intro."}).code == "VALIDATION_ERROR"
    assert error(*[{"op": "append", "text": "x"}] * 51).code == "LIMIT_EXCEEDED"


def test_a_part_is_a_section_a_line_range_or_what_fits_a_budget():
    section = patch.part(PAGE, section="Notes > Install")
    assert section["text"] == "### Install\n\nOld notes on installing."
    assert section["section"] == "Setup > Notes > Install" and not section["truncated"]
    lines = patch.part(PAGE, lines="9-11")
    assert lines["text"] == "# Setup\n\nIntro." and (lines["start_line"], lines["end_line"]) == (9, 11)
    assert patch.part(PAGE, lines="30-")["end_line"] == lines["total_lines"]
    assert patch.part(PAGE) is None
    with pytest.raises(MaceError):
        patch.part(PAGE, lines="999-1000")
    with pytest.raises(MaceError):
        patch.part(PAGE, section="Usage", lines="1-2")


def test_a_budget_never_cuts_a_code_fence_or_a_table_in_two():
    all_lines = PAGE.split("\n")
    fence = all_lines.index("```bash")
    for budget in range(100, len(PAGE.encode()) + 50, 7):
        cut = patch.part(PAGE, max_tokens=budget)
        shown = cut["text"].split("\n")
        assert cut["text"].count("```") % 2 == 0, budget
        if cut["truncated"]:
            assert not shown[-1].startswith("|") or shown[-1] == "| 1 | 2 |", budget
            assert cut["next_lines"] == f"{cut['end_line'] + 1}-{cut['total_lines']}"
            assert len(cut["text"].encode()) <= budget or cut["end_line"] <= fence + 1
        else:
            assert cut["end_line"] == cut["total_lines"]


def test_an_agent_reads_one_section_then_patches_it_as_a_proposal(setup):  # noqa: F811
    client, service, project = setup
    _, agent = connect(client, "Editor", capabilities=["pages"])
    first = service.call("create_page", OWNER, project_id=project, concept_id="concepts/setup", markdown=PAGE)
    part_before = service.call("read_page", agent, project_id=project, concept_id="concepts/setup")
    part = service.call(
        "read_page", agent, project_id=project, concept_id="concepts/setup", section="Usage", max_tokens=1000
    )
    assert part["markdown"].startswith("## Usage") and "Intro." not in part["markdown"]
    assert part["revision"] == first["revision"] and part["part"]["section"] == "Setup > Usage"
    job = service.call(
        "patch_page",
        agent,
        project_id=project,
        concept_id="concepts/setup",
        expected_revision=part["revision"],
        operations=[{"op": "replace", "old_text": "Use it.", "text": "Use it every day."}],
    )
    assert job["state"] == "needs_review" and job["patch"] == {"lines_added": 1, "lines_removed": 1}
    # Nothing changes until the owner accepts, and the review holds the whole patched page.
    assert (
        "every day"
        not in service.call("read_page", OWNER, project_id=project, concept_id="concepts/setup")["body"]
    )
    shown = review(client, project, job["id"])
    assert "Use it every day." in str(shown) and "Run the installer." in str(shown)
    response = client.post(f"/api/projects/{project}/jobs/{job['id']}/review", json={"accept": True})
    assert response.status_code == 200, response.text
    after = service.call("read_page", OWNER, project_id=project, concept_id="concepts/setup")
    # Only the patched line differs from the page as it was stored.
    assert after["body"] == part_before["body"].replace("Use it.", "Use it every day.")


def test_a_stale_revision_or_a_page_in_review_is_refused(setup):  # noqa: F811
    client, service, project = setup
    _, agent = connect(client, capabilities=["pages"])
    first = service.call("create_page", OWNER, project_id=project, concept_id="concepts/setup", markdown=PAGE)
    service.call(
        "patch_page",
        OWNER,
        project_id=project,
        concept_id="concepts/setup",
        expected_revision=first["revision"],
        operations=[{"op": "append", "text": "Owner note."}],
    )
    with pytest.raises(MaceError) as stale:
        service.call(
            "patch_page",
            agent,
            project_id=project,
            concept_id="concepts/setup",
            expected_revision=first["revision"],
            operations=[{"op": "append", "text": "Agent note."}],
        )
    assert stale.value.code == "REVISION_CONFLICT"
    current = service.call("read_page", agent, project_id=project, concept_id="concepts/setup")
    assert current["markdown"].endswith("Owner note.\n")
    patch_args = {
        "project_id": project,
        "concept_id": "concepts/setup",
        "expected_revision": current["revision"],
        "operations": [{"op": "append", "text": "Agent note."}],
    }
    service.call("patch_page", agent, **patch_args)
    with pytest.raises(MaceError) as waiting:
        service.call(
            "patch_page", agent, **{**patch_args, "operations": [{"op": "prepend", "text": "Again."}]}
        )
    assert waiting.value.code == "PAGE_IN_REVIEW"


def test_direct_publishing_applies_a_patch_but_never_to_a_protected_page(setup):  # noqa: F811
    client, service, project = setup
    _, agent = connect(client, capabilities=["pages"], direct_publish=True)
    free = service.call("create_page", agent, project_id=project, concept_id="concepts/free", markdown=PAGE)
    published = service.call(
        "patch_page",
        agent,
        project_id=project,
        concept_id="concepts/free",
        expected_revision=free["revision"],
        operations=[{"op": "append", "section": "Setup > Install", "text": "Then restart."}],
    )
    assert published["state"] == "published" and "Then restart." in published["markdown"]
    owned = service.call("create_page", OWNER, project_id=project, concept_id="concepts/owned", markdown=PAGE)
    assert owned["protected"] is True
    proposal = service.call(
        "patch_page",
        agent,
        project_id=project,
        concept_id="concepts/owned",
        expected_revision=owned["revision"],
        operations=[{"op": "append", "text": "x"}],
    )
    assert proposal["state"] == "needs_review"
    assert "concepts/free" in pages(service, project)


def test_patched_sources_must_be_real_and_a_read_only_connection_cannot_patch(setup):  # noqa: F811
    client, service, project = setup
    _, agent = connect(client, capabilities=["pages"])
    _, reader = connect(client, "Reader")
    first = service.call("create_page", OWNER, project_id=project, concept_id="concepts/setup", markdown=PAGE)
    invented = [{"op": "set_front_matter", "front_matter": {"sources": [{"id": "made-up"}]}}]
    for principal, code in ((agent, "VALIDATION_ERROR"), (reader, "FORBIDDEN")):
        with pytest.raises(MaceError) as refused:
            service.call(
                "patch_page",
                principal,
                project_id=project,
                concept_id="concepts/setup",
                expected_revision=first["revision"],
                operations=invented,
            )
        assert refused.value.code == code


def lines_of(spec):
    part = patch.part(PAGE, lines=spec)
    return part["start_line"], part["end_line"]


def test_lines_takes_a_short_range_in_the_forms_it_took():
    total = len(PAGE.split("\n")) - 1
    for spec in ("9-11", " 9 - 11 ", "\t9\t-\t11\n", "009-0011"):
        assert lines_of(spec) == (9, 11), spec
    assert lines_of("9") == lines_of(" 9 ") == (9, 9)
    assert lines_of("9-") == lines_of("9 - ") == (9, total)
    # Digits of other scripts are read as before; a superscript is not a digit.
    assert lines_of(chr(0x0669) + "-" + chr(0x0661) * 2) == (9, 11)
    # 64 characters, the longest value: padded, and with an end far past the page.
    assert lines_of(" " * 60 + "9-11") == (9, 11)
    assert lines_of("9-" + "9" * 62) == (9, total)
    for spec in (" ", "-", "-9", "9-11-12", "9 11", "x", chr(0x00B2), "11-9", "0-3", "0"):
        with pytest.raises(MaceError) as refused:
            patch.part(PAGE, lines=spec)
        assert refused.value.code == "VALIDATION_ERROR", spec


def test_a_longer_lines_value_is_refused_unread():
    for spec in (" " * 61 + "9-11", "9" * 65, "9" * 100, "9-" + " " * 100):
        with pytest.raises(MaceError) as refused:
            patch.part(PAGE, lines=spec)
        # Refused for its form: it was not read as a number and compared with the page.
        assert refused.value.code == "VALIDATION_ERROR" and "total_lines" not in refused.value.details


def test_a_lines_value_of_spaces_cannot_stall_the_service():
    """Any connection sends lines, a read-only one too, and may send 1 MiB."""
    code = """
import sys
from mace import patch
from mace.errors import MaceError

try:
    patch.part("One line.\\n", lines="1-" + " " * int(sys.argv[1]) + "x")
except MaceError as refused:
    assert refused.code == "VALIDATION_ERROR"
else:
    raise SystemExit("accepted")
"""
    assert completes(code, 20, str(512 * 1024))


# The pattern that patch.outline read headings with before. It is correct, and on a heading with
# a long run of spaces it tries each start in the run again. It stays here as the reference.
REFERENCE_HEADING = re.compile(r"^\s{0,3}(#{1,6})[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$")
HEADINGS = [
    "# Title",
    "## Title ##",
    "## Title ## ",
    "## Title \t###\t ",
    "## Title##",
    "# C#",
    "# a # b #",
    "# a ## b",
    "# a #\t#",
    "# a \\#",
    "# #",
    "# ##",
    "# # #",
    "#",
    "# ",
    "#\t",
    "#  \t ",
    "#a",
    "###### six",
    "####### seven",
    "   # indented by three",
    "    # indented by four",
    "\t# after a tab",
    "# Title\r",
    "# Title #\r",
    "# \xa0 Title \xa0 # \xa0",
]


def headings(markdown):
    return [(h["level"], h["text"], h["start_line"], h["end_line"]) for h in patch.outline(markdown)]


def reference_headings(markdown):
    """patch.outline as it was written with the reference pattern, for text without code fences."""
    lines, found = markdown.split("\n"), []
    for index, line in enumerate(lines):
        match = REFERENCE_HEADING.match(line)
        if match:
            found.append([len(match.group(1)), match.group(2).strip(), index + 1])
    last = len(lines) - (1 if lines and lines[-1] == "" else 0)
    for i, heading in enumerate(found):
        end = last
        for later in found[i + 1 :]:
            if later[0] <= heading[0]:
                end = later[2] - 1
                break
        heading.append(max(end, heading[2]))
    return [tuple(heading) for heading in found]


@pytest.mark.parametrize("line", HEADINGS)
def test_headings_match_the_reference_pattern(line):
    markdown = "Before.\n\n" + line + "\n\nText.\n"
    assert headings(markdown) == reference_headings(markdown)


def test_headings_keep_their_text_and_their_sections():
    assert [h[1] for h in headings("## Title ##\n#  \n# C# #\n####### seven\n# Title #\r\n")] == [
        "Title",
        "",
        "C#",
        "Title #",
    ]
    assert headings("# a\n## b\ntext\n### c\n## d\n# e\n\n```\n# f\n```\n") == [
        (1, "a", 1, 5),
        (2, "b", 2, 4),
        (3, "c", 4, 4),
        (2, "d", 5, 5),
        (1, "e", 6, 10),
    ]


def test_headings_match_the_reference_pattern_on_random_text():
    generator = random.Random(20261221)
    alphabet = ["#", "##", "######", "#######", " ", "  ", "    ", "\t", "a", "b #", "\\", "\r", "\xa0"]
    alphabet += ["\x0b", "\n", "\n", "\n# ", "\n## ", "\n### a", "\n#### ", "\n##### b ", "\n###### "]
    for _ in range(20000):
        markdown = "".join(generator.choice(alphabet) for _ in range(generator.randrange(0, 40)))
        assert headings(markdown) == reference_headings(markdown), repr(markdown)


def test_a_heading_with_a_long_run_of_spaces_cannot_stall_the_service():
    """read_page reads the outline of a stored page for any connection, patch_page for each operation."""
    code = (
        "import sys; from mace import patch; "
        "patch.part('# x' + ' ' * int(sys.argv[1]) + 'y\\n\\nText.\\n', outline_only=True)"
    )
    assert completes(code, 20, str(512 * 1024))


def test_a_page_of_headings_cannot_stall_the_service():
    code = "import sys; from mace import patch; patch.part('# a\\n' * int(sys.argv[1]), outline_only=True)"
    assert completes(code, 20, str(256 * 1024))


CUT = chr(0x2026)  # the mark that ends a heading cut in a shown path


def test_a_heading_path_shows_at_most_200_characters_of_each_heading():
    long = "A" * 300
    page = f"# {long}\n\n## b\n\n## b\n\n## c\n"
    outline = patch.part(page, outline_only=True)["outline"]
    shown = long[:200] + CUT
    assert [h["path"] for h in outline] == [shown] + [shown + " > " + t for t in "bbc"]
    assert outline[0]["text"] == long
    # A section is still named by its whole path, and an error shows the paths as the outline does.
    assert patch.find_section(page, long + " > c")["start_line"] == 7
    ambiguous = error({"op": "append", "section": "b", "text": "x"}, markdown=page)
    assert ambiguous.details["sections"] == [shown + " > b"] * 2


def test_a_cut_path_names_the_sections_it_can_mean_and_no_other():
    first = ("Release notes for the migration of the accounting system " * 4)[:200]
    page = (
        f"# {first}\n\n## Status\n\nOld system.\n\n# {first} (phase two)\n\n## Status\n\nNew system.\n\n"
        f"# {'Q' * 300}\n\n## Owner\n\nAnn.\n"
    )
    outline = patch.part(page, outline_only=True)["outline"]
    paths = [h["path"] for h in outline]
    assert paths[1] == first + " > Status" and paths[3] == first + CUT + " > Status"
    assert paths[5] == "Q" * 200 + CUT + " > Owner"
    # The heading of exactly 200 characters is not cut, and its path names its own Status.
    assert patch.find_section(page, paths[1])["start_line"] == outline[1]["start_line"]
    # The cut path of the other Status starts like both headings: it names both, so it names neither.
    ambiguous = error({"op": "append", "section": paths[3], "text": "x"}, markdown=page)
    assert ambiguous.code == "PATCH_AMBIGUOUS" and ambiguous.details["sections"] == [paths[1], paths[3]]
    assert patch.find_section(page, first + " (phase two) > Status")["start_line"] == outline[3]["start_line"]
    assert patch.find_section(page, paths[5])["start_line"] == outline[5]["start_line"]
    # A heading that ends in the mark itself is named by its text, as before.
    assert patch.find_section("# Intro" + CUT + "\n\nText.\n", "Intro" + CUT)["start_line"] == 1


def test_a_section_under_a_long_heading_cannot_stall_the_service():
    """Any connection names a section by its path, and under a long heading each path repeats it."""
    code = """
import sys
from mace import patch
from mace.errors import MaceError

size = int(sys.argv[1])
try:
    patch.part("# " + "A" * size + "\\n" + "## b\\n" * (size // 5), section="x > b")
except MaceError as refused:
    assert refused.code == "SECTION_NOT_FOUND"
else:
    raise SystemExit("found")
"""
    assert completes(code, 20, str(512 * 1024))


def reference_changes(before, after):
    """patch.changes as it counted before: the lines of a unified diff of the whole page."""
    added = removed = 0
    for line in difflib.unified_diff(before.split("\n"), after.split("\n"), lineterm="", n=0):
        if line.startswith("+") and not line.startswith("+++"):
            added += 1
        elif line.startswith("-") and not line.startswith("---"):
            removed += 1
    return {"lines_added": added, "lines_removed": removed}


def test_the_lines_of_a_patch_are_counted_as_a_unified_diff_counts_them():
    for operations in (
        [{"op": "replace", "old_text": "Use it.", "text": "Use it every day."}],
        [{"op": "append", "text": "The end."}],
        [{"op": "replace_section", "section": "Usage", "text": "Use it.\n\nDaily."}],
        [{"op": "replace_section", "section": "Notes", "text": ""}, {"op": "prepend", "text": "> Draft."}],
        [{"op": "set_front_matter", "front_matter": {"tags": ["ops", "setup"]}}],
        [{"op": "insert_before", "section": "Usage", "text": "---\n\n-- a\n++ b\n- c\n+ d"}],
        [{"op": "replace", "old_text": "| a | b |\n|---|---|", "text": "--- | ---\n++"}],
    ):
        patched = apply(*operations)
        assert patch.changes(PAGE, patched) == reference_changes(PAGE, patched), operations
    assert patch.changes(PAGE, apply({"op": "append", "text": "The end."})) == {
        "lines_added": 2,
        "lines_removed": 0,
    }
    generator = random.Random(20261221)
    lines = ["", "", "", "a", "b", "c", "d", "# T", "| k |", "```"]
    lines += ["- e", "-- f", "--- g", "+ h", "++ i", "+++ j"]
    for size in [30] * 4000 + [400] * 100:
        before = [generator.choice(lines) for _ in range(generator.randrange(size))]
        after = list(before)
        for _ in range(generator.randrange(1, 6)):
            at = generator.randrange(len(after) + 1)
            after[at : at + generator.randrange(4)] = generator.choices(lines, k=generator.randrange(4))
        before, after = "\n".join(before), "\n".join(after)
        assert patch.changes(before, after) == reference_changes(before, after), (before, after)


def test_a_patch_too_large_to_compare_counts_every_line_from_its_first_to_its_last():
    count = 4000
    before = ["Start."] + [str(i) for i in range(count)] + ["End.", ""]
    after = ["Start."] + [str(i ^ 1) for i in range(count)] + ["End.", ""]
    counts = patch.changes("\n".join(before), "\n".join(after))
    # Each pair of lines changed places. A comparison finds half of them again, after 8 million steps.
    assert counts == {"lines_added": count, "lines_removed": count}
    assert patch.changes("\n".join(before), "\n".join(before[:1] + before[-2:])) == {
        "lines_added": 0,
        "lines_removed": count,
    }


def test_a_word_replaced_here_and_there_in_a_long_page_is_counted_exactly():
    before = [f"Line {i} of the page." for i in range(20_000)]
    after = list(before)
    for i in range(160, 20_000, 333):  # 60 lines, each about a pass over the page for the comparison
        after[i] = after[i].replace("page", "book")
    counts = patch.changes("\n".join(before), "\n".join(after))
    assert counts == {"lines_added": 60, "lines_removed": 60}


@pytest.mark.parametrize("kind", ["swapped", "repeated"])
def test_counting_the_lines_of_a_patch_cannot_stall_the_service(kind):
    """An agent that may only propose page changes sends the patch, and the count is not a proposal."""
    code = """
import sys
from mace import patch

count = int(sys.argv[2])
before = [str(i) for i in range(count)]
after = [str(i ^ 1) for i in range(count)]  # each pair of lines changes places
if sys.argv[1] == "repeated":  # 150 lines repeat, afterwards in the opposite order
    before, after = [str(i % 150) for i in range(count)], [str((-i - 1) % 150) for i in range(count)]
counts = patch.changes("\\n".join(before), "\\n".join(after))
assert counts == {"lines_added": count, "lines_removed": count}, counts
"""
    assert completes(code, 20, kind, str(40_000))


def test_a_patch_that_is_refused_is_not_counted(setup, monkeypatch):  # noqa: F811
    client, service, project = setup
    _, agent = connect(client, capabilities=["pages"])
    first = service.call("create_page", OWNER, project_id=project, concept_id="concepts/setup", markdown=PAGE)
    args = {"project_id": project, "concept_id": "concepts/setup", "expected_revision": first["revision"]}
    waiting = service.call("patch_page", agent, **args, operations=[{"op": "append", "text": "Agent note."}])
    assert waiting["state"] == "needs_review" and waiting["patch"] == {"lines_added": 2, "lines_removed": 0}
    counted = []
    monkeypatch.setattr(patch, "changes", lambda before, after: counted.append(after) or {})
    for operations, code in (
        ([{"op": "prepend", "text": "Again."}], "PAGE_IN_REVIEW"),
        ([{"op": "set_front_matter", "front_matter": {"sources": [{"id": "made-up"}]}}], "VALIDATION_ERROR"),
        ([{"op": "append", "text": "x" * (2 * 1024 * 1024)}], "LIMIT_EXCEEDED"),
        ([{"op": "replace", "old_text": "Nowhere", "text": "x"}], "PATCH_NO_MATCH"),
    ):
        with pytest.raises(MaceError) as refused:
            service.call("patch_page", agent, **args, operations=operations)
        assert refused.value.code == code
    assert not counted
    # A patch that is written is counted, once.
    owned = service.call("patch_page", OWNER, **args, operations=[{"op": "append", "text": "Owner note."}])
    assert owned["markdown"].endswith("Owner note.\n") and len(counted) == 1


def test_a_replace_that_no_page_holds_is_refused_before_its_text_is_built():
    # 2 MiB of marks, each to become 64 MiB: 128 TiB, more than a process can address.
    marks, text = "X" * 2**21, "y" * 2**26
    refused = error(
        {"op": "replace", "old_text": "X", "text": text, "count": len(marks)},
        {"op": "replace", "old_text": "Nowhere", "text": "z"},
        markdown=marks,
    )
    assert (refused.code, refused.message) == ("LIMIT_EXCEEDED", "A page may contain at most 2 MiB.")
    # It is the first operation that is refused: the second one, which finds no text, is not reached.
    assert refused.details == {"operation": 0}
    with pytest.raises(MaceError) as written:
        okf.parse(PAGE + "x" * okf.MAX_PAGE_BYTES, "concepts/setup.md")
    assert (written.value.code, written.value.message) == (refused.code, refused.message)


def test_an_operation_may_not_add_or_leave_more_than_twice_a_page():
    limit = 2 * okf.MAX_PAGE_BYTES
    most = "x" * limit
    for operations, failing in (
        ([{"op": "append", "text": most}], 0),
        ([{"op": "replace", "old_text": "Intro.", "text": most}], 0),
        ([{"op": "replace", "old_text": "Install", "text": "x" * (limit // 2), "count": 2}], 0),
        ([{"op": "append", "text": "y"}, {"op": "replace_section", "section": "Usage", "text": most}], 1),
        ([{"op": "append", "text": "y"}, {"op": "append", "text": "z"}, {"op": "prepend", "text": most}], 2),
        ([{"op": "insert_after", "section": "Usage", "text": most + "x"}], 0),
    ):
        refused = error(*operations)
        assert (refused.code, refused.message) == ("LIMIT_EXCEEDED", "A page may contain at most 2 MiB.")
        assert refused.details == {"operation": failing}, operations[failing]["op"]
    # Newlines around a block are not part of it, and a text of exactly the bound is taken.
    padded = apply({"op": "append", "text": "\n" * limit + "The end." + "\n" * limit})
    assert padded.endswith("Old notes on installing.\n\nThe end.\n")
    last = PAGE[-9:]
    assert len(apply({"op": "replace", "old_text": last, "text": "x" * (limit - len(PAGE) + 9)})) == limit


def test_a_page_near_the_limit_is_patched_and_only_the_final_text_has_to_fit():
    room = okf.MAX_PAGE_BYTES - len(PAGE.encode())
    for filler in ("x" * room, chr(0xE9) * (room // 2), chr(0x1F600) * (room // 4)):
        full = PAGE + filler
        assert okf.MAX_PAGE_BYTES - 4 < len(full.encode()) <= okf.MAX_PAGE_BYTES
        same = apply({"op": "replace", "old_text": "Intro.", "text": "Start."}, markdown=full)
        assert len(same.encode()) == len(full.encode()) and okf.parse(same, "concepts/setup.md")
        shorter = apply({"op": "replace", "old_text": "Use it.", "text": ""}, markdown=full)
        assert shorter == full.replace("Use it.", "") and okf.parse(shorter, "concepts/setup.md")
        # Past the limit after the first operation, under it after the second.
        both = apply(
            {"op": "replace_section", "section": "Usage", "text": "Use it.\n\n" + "y" * 500_000},
            {"op": "replace", "old_text": "y" * 500_000, "text": ""},
            markdown=full,
        )
        assert "| a | b |" not in both and okf.parse(both, "concepts/setup.md")
        # A few bytes more than a page holds: patch_page builds the text and the write refuses it.
        longer = apply({"op": "replace", "old_text": "Intro.", "text": "Intro.!!!!!"}, markdown=full)
        with pytest.raises(MaceError) as refused:
            okf.parse(longer, "concepts/setup.md")
        assert (refused.value.code, refused.value.message) == (
            "LIMIT_EXCEEDED",
            "A page may contain at most 2 MiB.",
        )


def test_front_matter_that_no_page_holds_is_refused_before_it_is_written(monkeypatch):
    written = []
    monkeypatch.setattr(patch.yaml, "safe_dump", lambda *args, **kwargs: written.append(args) or "x: y")
    # yaml quotes a text that ends in a space, a tab or a line break, and writes all of it.
    for filler in ("x", " ", "\t", "\n"):
        description = "x" + filler * (2 * okf.MAX_PAGE_BYTES)
        refused = error({"op": "set_front_matter", "front_matter": {"description": description}})
        assert (refused.code, refused.message) == ("LIMIT_EXCEEDED", "A page may contain at most 2 MiB.")
        assert refused.details == {"operation": 0} and not written, repr(filler)
    # Values that fit are written as before.
    apply({"op": "set_front_matter", "front_matter": {"description": "x" * 1000, "tags": ["a", "b"]}})
    assert len(written) == 1


def test_many_small_front_matter_values_are_refused_before_they_are_written(monkeypatch):
    written = []
    monkeypatch.setattr(patch.yaml, "safe_dump", lambda *args, **kwargs: written.append(args) or "x: y")
    # Each item costs yaml at least "- " and a character, however short its value.
    for item in (0, "", None, False, 1.5, []):
        refused = error({"op": "set_front_matter", "front_matter": {"tags": [item] * okf.MAX_PAGE_BYTES}})
        assert (refused.code, refused.message) == ("LIMIT_EXCEEDED", "A page may contain at most 2 MiB."), (
            item
        )
        assert not written, repr(item)


def test_front_matter_is_measured_without_the_white_space_that_its_end_loses():
    # The new description is written last, and the white space at its end goes when it ends in a
    # no-break space, spaces before it included.
    for tail in (chr(0xA0) * (2 * okf.MAX_PAGE_BYTES), " " * (2 * okf.MAX_PAGE_BYTES) + chr(0x3000)):
        patched = apply({"op": "set_front_matter", "front_matter": {"description": "Short." + tail}})
        assert "\ndescription: Short.\n---\n" in patched and len(patched) < len(PAGE) + 100


def test_replace_keeps_its_count_and_takes_an_empty_text():
    assert "Install" not in apply({"op": "replace", "old_text": "Install", "text": "", "count": 2})
    assert error({"op": "replace", "old_text": "Install", "text": "", "count": 3}).details == {
        "operation": 0,
        "occurrences": 2,
    }
    # A passage that is not in the page is not found, whatever the size of either text.
    large = "y" * (2 * okf.MAX_PAGE_BYTES + 1)
    assert error({"op": "replace", "old_text": "Nowhere", "text": large}).code == "PATCH_NO_MATCH"
    assert error({"op": "replace", "old_text": large, "text": ""}).code == "PATCH_NO_MATCH"


def test_a_patch_past_the_page_limit_is_refused_as_update_page_refuses_it(setup):  # noqa: F811
    client, service, project = setup
    _, agent = connect(client, capabilities=["pages"])
    first = service.call("create_page", OWNER, project_id=project, concept_id="concepts/setup", markdown=PAGE)
    args = {"project_id": project, "concept_id": "concepts/setup", "expected_revision": first["revision"]}
    refusals = []
    for text in ("y" * okf.MAX_PAGE_BYTES, chr(0x1F600) * (okf.MAX_PAGE_BYTES // 3), "y" * 2**24):
        with pytest.raises(MaceError) as patched:
            service.call("patch_page", agent, **args, operations=[{"op": "append", "text": text}])
        with pytest.raises(MaceError) as updated:
            service.call("update_page", agent, **args, markdown=PAGE + text)
        assert (patched.value.code, patched.value.message) == (updated.value.code, updated.value.message)
        refusals.append((patched.value.code, patched.value.status, patched.value.details))
    assert refusals == [("LIMIT_EXCEEDED", 400, {})] * 2 + [("LIMIT_EXCEEDED", 400, {"operation": 0})]
