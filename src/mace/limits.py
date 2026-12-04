"""Locally configurable intake bounds; validated before accepting work."""

import os


def integer(name, default, minimum, maximum):
    value = os.environ.get(name, str(default))
    try:
        parsed = int(value)
    except ValueError:
        raise ValueError(f"{name} must be an integer.") from None
    if not minimum <= parsed <= maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}.")
    return parsed


MAX_INPUT = integer("MACE_MAX_INPUT_MIB", 50, 1, 200) * 1024 * 1024
BATCH_ITEMS = integer("MACE_BATCH_ITEMS", 20, 1, 100)
PDF_PAGES = integer("MACE_PDF_PAGES", 200, 1, 1000)
FETCH_SECONDS = integer("MACE_FETCH_SECONDS", 60, 1, 300)
REDIRECTS = integer("MACE_REDIRECTS", 5, 0, 10)
EXTRACT_SECONDS = integer("MACE_EXTRACT_SECONDS", 300, 10, 900)
SOURCE_TOKENS = integer("MACE_SOURCE_TOKENS", 100000, 512, 1000000)
PAGE_REVISIONS = integer("MACE_PAGE_REVISIONS", 50, 2, 500)
REVISION_BYTES = integer("MACE_REVISION_MIB", 16, 4, 256) * 1024 * 1024
CONVERTER_ENV = ("MACE_PDF_PAGES", "MACE_EXTRACT_SECONDS")
