"""Find connections reads every page of the connected projects for identifiers, in linear time."""

import random
import re

import pytest
from test_links import completes

from mace.workspace import Workspace

# The patterns that Find connections used before. They are correct, and three of them take
# quadratic time: "VAT" before a run of spaces is split between two repeats in every way, and
# an address or a name is tried from every word boundary of a run such as "a.a.a." or "A-A-A-".
# They stay here as the reference.
REFERENCE = (
    re.compile(
        r"\b(?:VAT|IVA|USt-?IdNr\.?|TVA|BTW|GST|ABN|EIN)\s*(?:no\.?|number|nr\.?|#)?[:\s]*([A-Z]{0,2}\s?[0-9][0-9A-Z .-]{6,16}[0-9A-Z])",
        re.I,
    ),
    re.compile(r"\bhttps?://[^\s)\]>\"']+", re.I),
    re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.I),
    re.compile(
        r"\b((?:[A-Z][\w&'-]+\s){0,3}[A-Z][\w&'-]+)\s+(?:Inc|Ltd|LLC|GmbH|AG|S\.?p\.?A|S\.?r\.?l|SA|SAS|BV|NV|plc|Oy|AB|ApS)\b\.?"
    ),
)
FOUND = {
    "Acme builds rockets. VAT IT12345678901.": {"it12345678901"},
    "Acme sells rockets abroad. VAT IT 123 456 789 01.": {"it12345678901"},
    "VAT No.: IT 12345678901": {"it12345678901"},
    "vat number\n\nit12345678901": {"it12345678901"},
    "USt-IdNr. DE 123456789, TVA nr FR 12 345678901": {"de123456789", "fr12345678901"},
    "VAT   #   IT-123.456.789-01": set(),
    "The VAT    rate rose to 22 per cent in 2025.": set(),
    "Write to jane.doe+news@example.org, or <info@acme-rockets.example>.": {
        "jane.doe+news@example.org",
        "info@acme-rockets.example",
    },
    "-john@example.com ...mary@example.org (mailto:x_y%z@example.co.uk)": {
        "john@example.com",
        "mary@example.org",
        "x_y%z@example.co.uk",
    },
    # An address starts at the first word boundary of its run, also behind a letter that it cannot hold.
    "garc\u00eda.jose@example.com and m\u00fcller@example.com": {".jose@example.com"},
    # One address ends inside a run, and the next starts there.
    "ann@example.com-bob@example.org": {"ann@example.com", "-bob@example.org"},
    "See https://example.com/a/b?c=d, (https://example.org/x) and <HTTP://EXAMPLE.NET/>.": {
        "https://example.com/a/b?c=d",
        "https://example.org/x",
        "http://example.net",
    },
    "Acme Rockets Ltd. builds them; 'Beta Trading S.p.A.' sells them.": {"acme rockets", "beta trading"},
    # A name starts at the first capital behind a word boundary, also in the middle of a run.
    "The e-Commerce Solutions GmbH met Smith-Jones & Partners LLC and d'Angelo Foods Inc": {
        "commerce solutions",
        "partners",
        "angelo foods",
    },
    "Erste Zweite Dritte Vierte AG-Tochter Beispiel GmbH": {"erste zweite dritte vierte", "tochter beispiel"},
    "Acme\nRockets\tLtd, AT&T Inc, Soci\u00e9t\u00e9 G\u00e9n\u00e9rale SA, \u00c9lan Vital Ltd": {
        "acme\nrockets",
        "soci\u00e9t\u00e9 g\u00e9n\u00e9rale",
    },
    "well-known state-of-the-art 3.5% year-on-year a.b.c. A-B-C- x@y": set(),
    "": set(),
}
# Pieces of identifiers and of what stands beside them, for random text.
PIECES = {
    "tax numbers": [
        *("VAT", "vat", "IVA", "USt-IdNr.", "UStIdNr", "TVA", "EIN", "no", "No.", "number", "nr.", "#", ":"),
        *(" ", "  ", "\n", "\t", "\u00a0", "IT", "DE", "1", "12345678901", "123", "456", "789 01"),
        *(".", "-", "x"),
    ],
    "addresses": [
        *("a", "b", "john", "Doe", ".", "-", "+", "%", "_", "@", "example", ".com", ".org", ".c", "@x.co"),
        *(" ", "\n", "<", ">", ",", ":", "1", "\u00e9", "\u0131", "\u212a"),
    ],
    "names": [
        *("A", "a", "Acme", "Rockets", "e", "the", "-", "'", "&", "_", "1", "\u00e9", "\u00c9"),
        *(" ", "  ", "\n", "Ltd", "GmbH", "AG", "Inc", "S.p.A", "S.r.l.", "SA", "SAS", "plc", ".", ",", "("),
    ],
}
# Shapes that make a pattern read one run many times: (start, a unit repeated to 512 KiB, end).
# With the reference patterns, the first eight took minutes to hours each at this size. The other
# five are their neighbours, which take the other branches of the new patterns.
HOSTILE = [
    ("VAT", " ", "x"),
    ("", "a.", ""),
    ("", "a.", "a@b"),
    ("x@", "b-", ""),
    ("", "A-", ""),
    ("", "A-", " x"),
    ("Ab", "a-", " x"),
    ("", "'A", ""),
    ("VAT no", " ", "x"),
    ("VAT", ":", ""),
    ("", "a@b.co.", ""),
    ("", "Aa ", ""),
    ("", "Ab Ltd-", ""),
]


def reference(body):
    """Workspace._identifiers as it was written with the reference patterns."""
    found = set()
    for pattern in REFERENCE:
        for match in pattern.finditer(body):
            value = match.group(1) if pattern.groups else match.group(0)
            value = (
                re.sub(r"[\s.-]", "", value).lower().rstrip("/") if pattern is REFERENCE[0] else value.lower()
            )
            if len(value) >= 6:
                found.add(value.rstrip("/.,;"))
    return found


@pytest.mark.parametrize("body", FOUND)
def test_identifiers_of_a_page(body):
    assert Workspace._identifiers({"body": body}) == FOUND[body] == reference(body)


@pytest.mark.parametrize("kind", PIECES)
def test_identifiers_match_the_reference_patterns_on_random_text(kind):
    generator = random.Random(20261221)
    for _ in range(20000):
        body = "".join(generator.choice(PIECES[kind]) for _ in range(generator.randrange(0, 14)))
        assert Workspace._identifiers({"body": body}) == reference(body), repr(body)


@pytest.mark.parametrize("start,unit,end", HOSTILE)
def test_identifiers_are_found_in_linear_time(start, unit, end):
    """An agent writes the page; the owner's estimate and every run, also a scheduled one, read it."""
    code = (
        "import sys; from mace.workspace import Workspace; "
        "Workspace._identifiers({'body': sys.argv[1] + sys.argv[2] * int(sys.argv[3]) + sys.argv[4]})"
    )
    assert completes(code, 20, start, unit, str(512 * 1024 // len(unit)), end)
