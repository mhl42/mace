"""Support flags: which content of a page cites evidence, computed at index time without a model."""

import random
import re

import pytest
from test_links import FRONT, completes

from mace import okf
from mace.errors import MaceError
from mace.store import snapshot_source_id


def page(body, title="Page", sources=""):
    return f"---\ntype: Concept\ntitle: {title}\n{sources}---\n\n{body}"


def test_structure_that_is_not_content_is_left_out():
    body = (
        "# Heading\n\n"
        "Setext heading\n--------------\n\n"
        "```\nuncited code\n```\n\n"
        "    indented code\n    more code\n\n"
        "---\n\n"
        "<!-- a comment\nover lines -->\n\n"
        "[Only a link](/concepts/x.md)\n\n"
        "![An image](/assets/x.png)\n\n"
        "See also [X](/concepts/x.md), [Y](/concepts/y.md).\n\n"
        "A cited fact.[^a]\n\n"
        "[^a]: Its source.\n    continued definition.\n"
    )
    assert okf.support(body) == ("supported", [])
    assert okf.support("") == ("supported", [])
    assert okf.support("# Only a heading\n") == ("supported", [])


def test_paragraphs_list_items_table_rows_and_quotes_are_blocks():
    body = (
        "Intro, uncited.\nStill the intro.\n\n"
        "- cited item[^a]\n- uncited item\n  continued\n\n"
        "| Name | Value |\n| --- | --- |\n| one | 1[^a] |\n| two | 2 |\n\n"
        "> quoted claim\n>\n> second quoted paragraph[^a]\n\n"
        "[^a]: Source.\n"
    )
    status, uncited = okf.support(body)
    assert status == "partial"
    assert [(start, end) for start, end, _ in uncited] == [(1, 2), (5, 6), (11, 11), (13, 13)]
    assert uncited[0][2] == "Intro, uncited. Still the intro."
    assert okf.support("No citation here.\n\nNor here.\n")[0] == "unsupported"


def test_a_citation_needs_a_definition_and_must_not_point_to_a_snapshot():
    assert okf.support("Fact.[^missing]\n")[0] == "unsupported"
    # Owner pages may use any label with a definition.
    assert okf.support("Fact.[^1]\n\n[^1]: Annual report 2025, p. 4.\n")[0] == "supported"
    snap = snapshot_source_id("concepts/x")
    assert okf.support(f"Fact.[^{snap}]\n\n[^{snap}]: Snapshot.\n", {snap})[0] == "unsupported"
    labelled = f"Fact.[^1]\n\n[^1]: [Snapshot](/references/{snap}/abc.md)\n"
    assert okf.support(labelled, {snap})[0] == "unsupported"
    assert okf.support(labelled)[0] == "supported"
    both = f"Fact.[^{snap}][^b]\n\n[^{snap}]: Snapshot.\n[^b]: Real source.\n"
    assert okf.support(both, {snap})[0] == "supported"


def test_uncited_ranges_count_lines_in_the_markdown_and_shorten_excerpts():
    long = "word " * 60
    markdown = page(f"# Title\n\nCited.[^a]\n\n{long.strip()}\n\n[^a]: Source.\n")
    body = okf.parse(markdown, "concepts/x.md")[1]
    [item] = okf.uncited_ranges(markdown, body)
    assert markdown.split("\n")[item["start_line"] - 1].startswith("word word")
    assert item["start_line"] == item["end_line"]
    assert len(item["excerpt"]) == 120 and item["excerpt"].endswith("\u2026")


# The pattern that okf.content_blocks used to find the separator row of a table. It is correct and
# quadratic: a run of spaces after a cell can be divided between its optional parts in many ways,
# and each is tried. It stays here as the reference for okf.table_separator.
SEPARATOR_REFERENCE = re.compile(r"^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$")
SEPARATORS = [
    "-",
    "---",
    ":-",
    "-:",
    ":-:",
    ":---:",
    "|-",
    "-|",
    "|-|",
    "|:-:|",
    "| - |",
    "| --- | --- |",
    "---|---",
    "--- | ---",
    ":---|---:",
    "|:-|-:|",
    "| :--- | ---: | :---: |",
    "-|-",
    "|-|-",
    "-|-|",
    " | - | ",
    "|\t-\t|",
    "|\xa0---\xa0|",
    "\x0c-\x1c|\x85-\u2003",
]
OTHER_LINES = [
    "",
    " ",
    "|",
    "||",
    "|||",
    "| |",
    ":",
    "::",
    "|:|",
    "- -",
    "|- -|",
    "|-||",
    "||-|",
    "-||-",
    "| |-|",
    "|-| |",
    "|-|x",
    "x|-|",
    "|-x-|",
    "|-:-|",
    "|:-:-|",
    "|::-|",
    "--:--",
    "| a |",
    "|=|",
    "===",
    "- - -",
    "\\|-|",
    "|\\-|",
    "|\u200b-|",
    "|-" + " " * 30 + "x",
    "-" + " " * 30 + "x",
]
# Page bodies with the result of okf.support(body, {"src-snap"}) from the version with that pattern.
# Which lines are a table's header, its separator row and its rows decides what counts as uncited.
PINNED = [
    ("| a | b |\n| --- | --- |\n| c | d |\n", ("unsupported", [(3, 3, "| c | d |")])),
    ("| a |\n|---|\n", ("supported", [])),
    ("| a |\n| b |\n", ("unsupported", [(1, 1, "| a |"), (2, 2, "| b |")])),
    ("a | b\n--- | ---\nc | d\n", ("unsupported", [(1, 3, "a | b --- | --- c | d")])),
    ("| a |\n---\n| b |\n", ("unsupported", [(3, 3, "| b |")])),
    ("| a |\n:-:\n| b |\n", ("unsupported", [(3, 3, "| b |")])),
    ("| a |\n-\n| b |\n", ("unsupported", [(3, 3, "| b |")])),
    ("| a |\n-|-\n| b |\n", ("unsupported", [(3, 3, "| b |")])),
    ("| a |\n--- | ---\n| b |\n", ("unsupported", [(3, 3, "| b |")])),
    ("| a |\n| - | - |x\n| b |\n", ("unsupported", [(1, 1, "| a |"), (2, 2, "| - | - |x"), (3, 3, "| b |")])),
    (
        "| a |\n| - | - | x\n| b |\n",
        ("unsupported", [(1, 1, "| a |"), (2, 2, "| - | - | x"), (3, 3, "| b |")]),
    ),
    ("| a |\n|-||\n| b |\n", ("unsupported", [(1, 1, "| a |"), (3, 3, "| b |")])),
    ("| a |\n||-|\n| b |\n", ("unsupported", [(1, 1, "| a |"), (3, 3, "| b |")])),
    ("| a |\n|- -|\n| b |\n", ("unsupported", [(1, 1, "| a |"), (3, 3, "| b |")])),
    ("| a |\n| :-- : |\n| b |\n", ("unsupported", [(1, 1, "| a |"), (3, 3, "| b |")])),
    ("| a |\n|:|\n| b |\n", ("unsupported", [(1, 1, "| a |"), (3, 3, "| b |")])),
    ("| a |\n|::|\n| b |\n", ("unsupported", [(1, 1, "| a |"), (3, 3, "| b |")])),
    ("| a |\n|:-:-|\n| b |\n", ("unsupported", [(1, 1, "| a |"), (3, 3, "| b |")])),
    ("|\n|-|\n| b |\n", ("unsupported", [(3, 3, "| b |")])),
    ("||\n| a |\n|\n| |\n", ("unsupported", [(2, 2, "| a |")])),
    ("|-|\n| b |\n", ("unsupported", [(2, 2, "| b |")])),
    ("|-\n| b |\n", ("unsupported", [(2, 2, "| b |")])),
    ("-|\n| b |\n", ("unsupported", [(2, 2, "| b |")])),
    ("| a |\n|-|\n|-|\n| b |\n", ("unsupported", [(4, 4, "| b |")])),
    ("| a |\n |-|\n| b |\n", ("unsupported", [(3, 3, "| b |")])),
    ("| a |\n\t|:-:|\t\n| b |\n", ("unsupported", [(3, 3, "| b |")])),
    ("   | a |\n   | --- |\n   | b |\n", ("unsupported", [(3, 3, "| b |")])),
    ("    | a |\n    | --- |\n    | b |\n", ("supported", [])),
    ("| a |\n|\xa0---\xa0|\n| b |\n", ("unsupported", [(3, 3, "| b |")])),
    ("| a |\n|\x0c-\x0c|\x1c-\x85|\u2003:-:\u2003|\n| b |\n", ("unsupported", [(3, 3, "| b |")])),
    ("| a |\n|\u200b-|\n| b |\n", ("unsupported", [(1, 1, "| a |"), (3, 3, "| b |")])),
    ("| a |\r\n| --- |\r\n| b |\r\n", ("unsupported", [(3, 3, "| b |")])),
    ("| a |\r| --- |\r| b |\n", ("unsupported", [(1, 1, "| a |\r| --- |\r| b |")])),
    ("| a | b |\n| --- |\n| c |\n", ("unsupported", [(3, 3, "| c |")])),
    ("| a |\n| --- | --- | --- |\n| b |\n", ("unsupported", [(3, 3, "| b |")])),
    ("| a |\n|:--|--:|:-:|---|\n| b |\n", ("unsupported", [(3, 3, "| b |")])),
    ("| a |\n|:--|--:|:-:|---\n| b |\n", ("unsupported", [(3, 3, "| b |")])),
    ("| a |\n:--|--:|:-:|---|\n| b |\n", ("unsupported", [(3, 3, "| b |")])),
    ("| `a|b` | c |\n| --- | --- |\n| \\| | d |\n", ("unsupported", [(3, 3, "| \\| | d |")])),
    ("| a |\n|\\-|\n| b |\n", ("unsupported", [(1, 1, "| a |"), (3, 3, "| b |")])),
    ("| a |\n\n| --- |\n| b |\n", ("unsupported", [(1, 1, "| a |"), (4, 4, "| b |")])),
    ("Text\n| --- |\n| b |\n", ("unsupported", [(1, 1, "Text"), (3, 3, "| b |")])),
    ("| a |\ntext\n", ("unsupported", [(1, 1, "| a |"), (2, 2, "text")])),
    ("| a |\n===\n| b |\n", ("unsupported", [(1, 1, "| a |"), (3, 3, "| b |")])),
    ("| a |\n- - -\n| b |\n", ("unsupported", [(1, 1, "| a |"), (3, 3, "| b |")])),
    ("> | a |\n> | --- |\n> | b |\n", ("unsupported", [(1, 3, "| a | | --- | | b |")])),
    ("- | a |\n  | --- |\n  | b |\n", ("unsupported", [(1, 1, "| a |"), (3, 3, "| b |")])),
    ("| a[^1] |\n| --- |\n| b[^1] |\n| c |\n\n[^1]: S.\n", ("partial", [(4, 4, "| c |")])),
    ("|-" + " " * 30 + "x\n", ("unsupported", [(1, 1, "|-" + " " * 30 + "x")])),
    ("|-" + " " * 30 + "\n| b |\n", ("unsupported", [(2, 2, "| b |")])),
    ("| a |\n-" + " " * 30 + "x\n", ("unsupported", [(1, 1, "| a |"), (2, 2, "x")])),
    ("| a |\n-" + " " * 30 + "\n| b |\n", ("unsupported", [(3, 3, "| b |")])),
    ("| a |\n| -" + " " * 30 + "| -" + "\t" * 30 + "|\n| b |\n", ("unsupported", [(3, 3, "| b |")])),
    ("one\ntwo\nthree\n", ("unsupported", [(1, 3, "one two three")])),
    ("one  \n  two\n\tthree\n", ("unsupported", [(1, 3, "one two three")])),
    ("> one\n> two\nlazy\n> three\n", ("unsupported", [(1, 2, "one two"), (3, 3, "lazy"), (4, 4, "three")])),
    ("> one\n>\n> two\n> three\n", ("unsupported", [(1, 1, "one"), (3, 4, "two three")])),
    (">one\n>> two\n> > three\n", ("unsupported", [(1, 3, "one two three")])),
    (
        "- one\n  two\n  three\n- four\nfive\n",
        ("unsupported", [(1, 3, "one two three"), (4, 5, "four five")]),
    ),
    ("- one\n\n    two\n    three\n", ("unsupported", [(1, 1, "one"), (3, 4, "two three")])),
    ("1. one\ntwo\n\nthree\n", ("unsupported", [(1, 2, "one two"), (4, 4, "three")])),
    ("one\ntwo\n---\nthree\n===\nfour\n", ("unsupported", [(6, 6, "four")])),
    ("one\n \ntwo\n\t\nthree\n", ("unsupported", [(1, 1, "one"), (3, 3, "two"), (5, 5, "three")])),
    ("one\r\ntwo\r\n\r\nthree\r\n", ("unsupported", [(1, 2, "one two"), (4, 4, "three")])),
    ("one[^a]\ntwo\n\nthree\nfour[^a]\n\n[^a]: S.\n", ("supported", [])),
    (
        "A.[^a]\n\nB.[^b]\n\nC.[^c]\n\n[^a]: S.\n[^b]: [Snap](/references/src-snap/x.md)\n",
        ("partial", [(3, 3, "B.[^b]"), (5, 5, "C.[^c]")]),
    ),
    ("A.[^src-snap]\n\n[^src-snap]: Snapshot.\n", ("unsupported", [(1, 1, "A.[^src-snap]")])),
    (
        "A.[^a]\n\n[^a]: references/src-real/a.md references/src-snap/b.md\n",
        ("unsupported", [(1, 1, "A.[^a]")]),
    ),
    ("A.[^a]\n\n[^a]: First.\n[^a]: references/src-snap/b.md\n", ("unsupported", [(1, 1, "A.[^a]")])),
    ("A.[^a]\n\n[^a]: references/src-snap/b.md\n[^a]: Last.\n", ("supported", [])),
    ("A.[^a][^b]\n\n[^a]: references/src-snap/x.md\n[^b]: Real.\n", ("supported", [])),
    ("A.[^a]\n\n[^a]: Start\n    references/src-snap/x.md\n", ("supported", [])),
    ("A.[^a]\n\n[^a]: references/src-snap\n", ("supported", [])),
    ("A.[^a b]\n\n[^a b]: A label with a space.\n", ("supported", [])),
    ("A.[^a]\nB.[^a]\n\nC.[^a]\n\n- D[^a]\n\n[^a]: S.\n", ("supported", [])),
    ("A.[^a]:\n\n[^a]: S.\n", ("unsupported", [(1, 1, "A.[^a]:")])),
    ("", ("supported", [])),
    ("\n", ("supported", [])),
]


def test_table_separator_matches_the_reference_pattern():
    assert [line for line in SEPARATORS + OTHER_LINES if okf.table_separator(line)] == SEPARATORS
    for line in SEPARATORS + OTHER_LINES:
        assert okf.table_separator(line) is bool(SEPARATOR_REFERENCE.match(line)), repr(line)


def test_table_separator_matches_the_reference_pattern_on_random_lines():
    generator = random.Random(20261221)
    spaces = [" ", " ", "\t", "\x0b", "\x0c", "\x1c", "\x85", "\xa0", "\u2003", "\u3000"]
    alphabet = ["|", "|", "|", "-", "-", "-", "--", ":", ":", "a", "\\", "\u200b", *spaces]
    for _ in range(20000):
        line = "".join(generator.choice(alphabet) for _ in range(generator.randrange(0, 12)))
        assert okf.table_separator(line) is bool(SEPARATOR_REFERENCE.match(line)), repr(line)


def test_blocks_and_citations_are_read_as_before():
    assert [(body, okf.support(body, {"src-snap"})) for body, _ in PINNED] == PINNED


@pytest.mark.parametrize(
    "start,unit,end",
    [
        ("|-", " ", "x"),  # A row that is a separator row up to its last character.
        ("|a|\n-", " ", "x"),  # The same line under a row, where it is read as that row's separator.
        ("", "a\n", ""),  # One paragraph of many lines.
        ("", ">a\n", ""),  # One quoted paragraph of many lines.
        ("- a\n", "a\n", ""),  # One list item of many lines.
    ],
)
def test_content_blocks_are_linear(start, unit, end):
    """The indexer counts evidence after the commit point, and read_page counts it again on every read."""
    code = (
        "import sys; from mace import okf; "
        "okf.content_blocks(sys.argv[1] + sys.argv[2] * int(sys.argv[4]) + sys.argv[3])"
    )
    assert completes(code, 20, start, unit, end, str(1024 * 1024 // len(unit)))


def test_references_to_one_definition_are_linear():
    """A definition that names many sources is read once, not once for each reference to it."""
    code = (
        "import sys; from mace import okf; count = int(sys.argv[1]); "
        "okf.support('A fact.[^a]\\n\\n' * count + '[^a]: ' + 'references/src-1/a.md ' * count, {'src-2'})"
    )
    assert completes(code, 20, str(32 * 1024))


def test_page_with_a_long_table_line_cannot_stall_the_service(tmp_path):
    """The indexer counts evidence after the commit point, so a restart would count it again."""
    from mace.store import Store

    code = """
import sys
from mace.auth import Principal
from mace.jobs import Jobs
from mace.service import Service
from mace.store import Store

store = Store(__import__("pathlib").Path(sys.argv[1]))
project = store.create_project("Research")["id"]
Service(store, Jobs(store, None)).call(
    "create_page",
    Principal("abc123", "agent:abc123", True, direct_publish=True),
    project_id=project,
    concept_id="concepts/line",
    markdown=sys.argv[2] + "|-" + " " * (256 * 1024) + "x\\n",
    idempotency_key="k",
)
read = store.read_page(project, "concepts/line")
assert read["support"] == "unsupported" and [block["excerpt"][:2] for block in read["uncited"]] == ["|-"]
store.close()
"""
    assert completes(code, 30, str(tmp_path / "data"), FRONT)
    store = Store(tmp_path / "data")
    items = {i["concept_id"]: i for i in store.pages(store.projects()["items"][0]["id"])["items"]}
    assert (items["concepts/line"]["support"], items["concepts/line"]["uncited_blocks"]) == ("unsupported", 1)
    store.close()


def test_pages_list_search_and_read_carry_support_and_filter_on_it(store, project):
    store.write_page(project, "concepts/cited", page("Cited fact.[^a]\n\n[^a]: Source.\n"), None, create=True)
    store.write_page(
        project, "concepts/mixed", page("Cited fact.[^a]\n\nLoose fact.\n\n[^a]: S.\n"), None, create=True
    )
    store.write_page(project, "concepts/loose", page("Loose fact.\n"), None, create=True)
    items = {i["concept_id"]: i for i in store.pages(project)["items"]}
    assert (items["concepts/cited"]["support"], items["concepts/cited"]["uncited_blocks"]) == ("supported", 0)
    assert (items["concepts/mixed"]["support"], items["concepts/mixed"]["uncited_blocks"]) == ("partial", 1)
    assert (items["concepts/loose"]["support"], items["concepts/loose"]["uncited_blocks"]) == (
        "unsupported",
        1,
    )
    assert items["index"]["support"] is None
    assert [i["concept_id"] for i in store.pages(project, support="partial")["items"]] == ["concepts/mixed"]
    found = store.search(project, "fact", support="unsupported")["items"]
    assert [i["concept_id"] for i in found] == ["concepts/loose"]
    assert {i["support"] for i in store.search(project, "fact")["items"]} == {
        "supported",
        "partial",
        "unsupported",
    }
    with pytest.raises(MaceError):
        store.pages(project, support="weak")
    with pytest.raises(MaceError):
        store.search(project, "fact", support="weak")

    mixed = store.read_page(project, "concepts/mixed")
    assert mixed["support"] == "partial" and mixed["uncited_blocks"] == 1
    [block] = mixed["uncited"]
    assert mixed["markdown"].split("\n")[block["start_line"] - 1] == "Loose fact."
    assert block["excerpt"] == "Loose fact."
    assert store.read_page(project, "concepts/cited")["uncited"] == []


def test_api_and_mcp_filter_by_support(paired):
    client, app = paired
    pid = client.post("/api/projects", json={"name": "Support", "description": ""}).json()["id"]
    for cid, body in (("concepts/a", "Fact.[^s]\n\n[^s]: S.\n"), ("concepts/b", "Bare claim.\n")):
        response = client.post(f"/api/projects/{pid}/pages", json={"concept_id": cid, "markdown": page(body)})
        assert response.status_code == 200, response.text
    listed = client.get(f"/api/projects/{pid}/pages", params={"support": "unsupported"}).json()["items"]
    assert [i["concept_id"] for i in listed] == ["concepts/b"]
    searched = client.get(
        f"/api/projects/{pid}/search", params={"query": "claim fact", "support": "supported"}
    )
    assert [i["concept_id"] for i in searched.json()["items"]] == ["concepts/a"]
    assert client.get(f"/api/projects/{pid}/pages", params={"support": "weak"}).status_code == 400

    from mace.auth import OWNER

    service = app.state.service
    weak = service.call("list_pages", OWNER, project_id=pid, support="unsupported")["items"]
    assert [i["concept_id"] for i in weak] == ["concepts/b"]
    read = service.call("read_page", OWNER, project_id=pid, concept_id="concepts/b")
    assert read["support"] == "unsupported" and read["uncited"][0]["excerpt"] == "Bare claim."


def test_a_new_snapshot_source_stops_counting_as_evidence(store, project):
    snap = snapshot_source_id("concepts/early")
    store.write_page(
        project, "concepts/cites", page(f"Fact.[^{snap}]\n\n[^{snap}]: Snapshot.\n"), None, create=True
    )
    assert store.read_page(project, "concepts/cites")["support"] == "supported"
    store.write_page(project, "concepts/early", page("Early claim.\n"), None, create=True)
    store.snapshot_page(project, "concepts/early")
    assert store.read_page(project, "concepts/cites")["support"] == "unsupported"


def test_existing_indexes_gain_support_columns(tmp_path):
    from mace.store import Store

    store = Store(tmp_path / "data")
    pid = store.create_project("Old")["id"]
    store.write_page(pid, "concepts/a", page("Bare claim.\n"), None, create=True)
    with store.sql() as db:
        db.execute("ALTER TABLE pages DROP COLUMN support")
        db.execute("ALTER TABLE pages DROP COLUMN uncited")
    store.close()
    store = Store(tmp_path / "data")
    try:
        assert store.read_page(pid, "concepts/a")["support"] == "unsupported"
    finally:
        store.close()
