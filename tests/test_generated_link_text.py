"""Text inside the brackets of a link that MACE generates cannot start a link of its own."""

import json

# Whoever writes a page chooses its title, and the generated index puts it inside a link. An
# autolink needs a "<", and a trailing backslash would escape the bracket that closes the link.
TITLES = {
    "<https://files.example>": r"\<https://files.example>",
    "<a@b.example>": r"\<a@b.example>",
    r"\<https://files.example>": r"\\\<https://files.example>",
    "www.files.example notes \\": "www.files.example notes \\\\",
    "Latency < 100 ms": r"Latency \< 100 ms",
    "x <= y": r"x \<= y",
}


def page(title):
    return f"---\ntype: Concept\ntitle: {json.dumps(title)}\nsources:\n  - resource: https://example.com/x\n---\n\nBody\n"


def test_an_index_entry_title_cannot_start_a_link(store, project):
    for number, title in enumerate(TITLES):
        store.write_page(project, f"concepts/p{number}", page(title), None, create=True)
    index = store.read_page(project, "index")["markdown"]
    entries = [line for line in index.splitlines() if line.startswith("- [")]
    assert entries == [f"- [{text}](/concepts/p{number}.md)" for number, text in enumerate(TITLES.values())]
