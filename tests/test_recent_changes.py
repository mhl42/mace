"""recent_changes: what changed in a project's pages since an agent last looked."""

from datetime import datetime, timedelta, timezone

import pytest
from test_agent_security import connect, page, setup  # noqa: F401  (the fixture)

from mace.auth import OWNER
from mace.errors import MaceError

START = datetime(2026, 3, 1, 10, tzinfo=timezone.utc)


def changes(service, principal, project, **arguments):
    return service.call("recent_changes", principal, project_id=project, **arguments)


def pages_at(service, project, **microseconds):
    """Create one page for each name, that many microseconds after START.

    The time is stored as util.now() writes it: UTC, without decimal places in a whole second."""
    for name, after in microseconds.items():
        concept_id = f"concepts/{name}"
        service.call("create_page", OWNER, project_id=project, concept_id=concept_id, markdown=page(name))
        at = (START + timedelta(microseconds=after)).isoformat().replace("+00:00", "Z")
        with service.store.sql() as db:
            db.execute("UPDATE revisions SET at=? WHERE project=? AND id=?", (at, project, concept_id))


def changed(service, principal, project, since):
    """The names of the pages changed after since, in order."""
    items = changes(service, principal, project, since=since)["items"]
    return "".join(i["concept_id"].rsplit("/", 1)[1] for i in items)


def test_a_saved_next_returns_exactly_the_changes_since_with_who_made_them(setup):  # noqa: F811
    client, service, project = setup
    _, agent = connect(client, "Helper", capabilities=["pages"], direct_publish=True)
    first = service.call(
        "create_page", OWNER, project_id=project, concept_id="concepts/a", markdown=page("A")
    )
    seen = changes(service, agent, project)
    assert [(i["concept_id"], i["change"], i["actor"]) for i in seen["items"]] == [
        ("concepts/a", "created", "human:owner")
    ]
    assert seen["items"][0]["title"] == "A" and not seen["more"]
    # Nothing new: the same next comes back, with no items.
    assert changes(service, agent, project, since=seen["next"]) == {**seen, "items": []}
    # The owner edits a page, an agent publishes one, and the owner deletes one.
    service.call(
        "update_page",
        OWNER,
        project_id=project,
        concept_id="concepts/a",
        markdown=page("A", "Changed."),
        expected_revision=first["revision"],
    )
    service.call("create_page", agent, project_id=project, concept_id="concepts/b", markdown=page("B"))
    deletion = service.call(
        "propose_page_delete", agent, project_id=project, concept_id="concepts/b", reason="Duplicate."
    )
    response = client.post(f"/api/projects/{project}/jobs/{deletion['id']}/review", json={"accept": True})
    assert response.status_code == 200, response.text
    later = changes(service, agent, project, since=seen["next"])
    assert [(i["concept_id"], i["change"]) for i in later["items"]] == [
        ("concepts/a", "changed"),
        ("concepts/b", "created"),
        ("concepts/b", "deleted"),
    ]
    assert later["items"][1]["actor_label"] == "Helper"
    # Generated indexes and logs are not listed.
    assert all(not i["concept_id"].endswith(("index", "log")) for i in later["items"])
    assert changes(service, agent, project, since=later["next"])["items"] == []


def test_limit_pages_through_and_waiting_proposals_are_listed(setup):  # noqa: F811
    client, service, project = setup
    _, agent = connect(client, capabilities=["pages"])
    start = changes(service, agent, project)["next"]
    for name in "abcde":
        service.call(
            "create_page", OWNER, project_id=project, concept_id=f"concepts/{name}", markdown=page(name)
        )
    one = changes(service, agent, project, since=start, limit=2)
    assert [i["concept_id"] for i in one["items"]] == ["concepts/a", "concepts/b"] and one["more"]
    two = changes(service, agent, project, since=one["next"], limit=10)
    assert [i["concept_id"] for i in two["items"]] == ["concepts/c", "concepts/d", "concepts/e"]
    assert not two["more"]
    # Without since, the latest changes, still oldest first.
    assert [i["concept_id"] for i in changes(service, agent, project, limit=2)["items"]] == [
        "concepts/d",
        "concepts/e",
    ]
    read = service.call("read_page", agent, project_id=project, concept_id="concepts/a")
    proposal = service.call(
        "update_page",
        agent,
        project_id=project,
        concept_id="concepts/a",
        markdown=page("a", "Proposed."),
        expected_revision=read["revision"],
    )
    [waiting] = changes(service, agent, project, since=two["next"])["waiting"]
    assert waiting["id"] == proposal["id"] and waiting["pages"] == ["concepts/a"]
    # An ISO time works as since too.
    assert changes(service, agent, project, since="2000-01-01T00:00:00Z")["items"]
    with pytest.raises(MaceError) as bad:
        changes(service, agent, project, since="yesterday")
    assert bad.value.code == "VALIDATION_ERROR"


def test_an_iso_time_is_one_instant_in_every_spelling(setup):  # noqa: F811
    client, service, project = setup
    _, agent = connect(client)
    pages_at(service, project, a=250_000, b=750_000)
    # Half a second after START, between the two changes.
    for since in (
        "2026-03-01T10:00:00.500000Z",
        "2026-03-01T10:00:00.500000+00:00",
        "2026-03-01T10:00:00.500000",  # Without a zone, UTC.
        "2026-03-01T10:00:00.500Z",
        "2026-03-01 10:00:00.500000+00:00",
        "2026-03-01T15:00:00.500000+05:00",
        "2026-03-01T02:00:00.500000-08:00",
        "2026-02-28T23:30:00.500000-10:30",
    ):
        assert changed(service, agent, project, since) == "b", since


def test_a_time_is_compared_to_the_microsecond(setup):  # noqa: F811
    client, service, project = setup
    _, agent = connect(client)
    pages_at(service, project, a=250_000, b=750_000, c=1_000_000, d=1_500_000)
    stored = [i["at"] for i in changes(service, agent, project)["items"]]
    assert stored[1:3] == ["2026-03-01T10:00:00.750000Z", "2026-03-01T10:00:01Z"]
    for since, later in {
        "2026-03-01T10:00:00Z": "abcd",
        "2026-03-01T10:00:00.250Z": "bcd",  # A change at that very time is not after it.
        "2026-03-01T10:00:00.700Z": "bcd",
        "2026-03-01T10:00:00.750000Z": "cd",
        "2026-03-01T10:00:00.999999Z": "cd",
        "2026-03-01T10:00:01Z": "d",
        "2026-03-01T10:00:01.250Z": "d",
        "2026-03-01T10:00:01.500000Z": "",
        "2026-03-01T10:00:02Z": "",
    }.items():
        assert changed(service, agent, project, since) == later, since


def test_since_that_is_neither_a_number_nor_a_time_is_refused(setup):  # noqa: F811
    client, service, project = setup
    _, agent = connect(client)
    pages_at(service, project, a=0)
    # isdigit() is true for a superscript two, and SQLite holds no integer from 2**63 on.
    for since in (
        "\N{SUPERSCRIPT TWO}",
        "9" * 20,
        str(2**63),
        "c",
        "c\N{SUPERSCRIPT TWO}",
        "c" + str(2**63),
        "c-1",
    ):
        with pytest.raises(MaceError) as bad:
            changes(service, agent, project, since=since)
        assert bad.value.code == "VALIDATION_ERROR", since
    assert changes(service, agent, project, since=str(2**63 - 1))["items"] == []
    assert changed(service, agent, project, "0") == "a"


def test_a_connection_sees_only_its_projects(setup):  # noqa: F811
    client, service, project = setup
    other = client.post("/api/projects", json={"name": "Elsewhere"}).json()["id"]
    _, agent = connect(client, projects=[project])
    with pytest.raises(MaceError) as refused:
        changes(service, agent, other)
    assert refused.value.code == "PROJECT_NOT_FOUND"  # Out of scope looks like no project at all.


def digits(cursor):
    return int("".join(c for c in cursor if c.isdigit()))


def test_next_and_seq_tell_nothing_about_other_projects(setup):  # noqa: F811
    client, service, alpha = setup
    beta = client.post("/api/projects", json={"name": "Beta"}).json()["id"]
    _, agent = connect(client, projects=[alpha])
    cursor = changes(service, agent, alpha)["next"]
    seen = []
    for round_, elsewhere in enumerate((7, 0, 3)):
        for n in range(elsewhere):
            service.call(
                "create_page",
                OWNER,
                project_id=beta,
                concept_id=f"concepts/b{round_}-{n}",
                markdown=page("B"),
            )
        service.call(
            "create_page", OWNER, project_id=alpha, concept_id=f"concepts/a{round_}", markdown=page("A")
        )
        result = changes(service, agent, alpha, since=cursor)
        assert [i["concept_id"] for i in result["items"]] == [f"concepts/a{round_}"]
        seen.append((digits(result["next"]), result["items"][0]["seq"]))
        cursor = result["next"]
    # One change in Alpha per round moves both by one, whatever Beta wrote in between.
    assert [n - seen[0][0] for n, _ in seen] == [0, 1, 2]
    assert [position for _, position in seen] == [1, 2, 3]


def test_a_numeric_next_from_an_earlier_version_still_works_once(setup):  # noqa: F811
    client, service, project = setup
    _, agent = connect(client)
    pages_at(service, project, a=0)
    with service.store.sql() as db:
        legacy = db.execute("SELECT max(seq) FROM revisions WHERE project=?", (project,)).fetchone()[0]
    pages_at(service, project, b=1)
    result = changes(service, agent, project, since=str(legacy))
    assert [i["concept_id"] for i in result["items"]] == ["concepts/b"]
    assert not result["next"].isdigit()  # The next cursor is the new kind.
    assert changes(service, agent, project, since=result["next"])["items"] == []
    pages_at(service, project, c=2)
    assert changed(service, agent, project, result["next"]) == "c"


def test_next_survives_pruned_history(setup):  # noqa: F811
    client, service, project = setup
    _, agent = connect(client)
    first = service.call(
        "create_page", OWNER, project_id=project, concept_id="concepts/a", markdown=page("a")
    )
    service.call(
        "update_page",
        OWNER,
        project_id=project,
        concept_id="concepts/a",
        markdown=page("a", "Changed."),
        expected_revision=first["revision"],
    )
    cursor = changes(service, agent, project)["next"]
    service.store.clear_history(project, "concepts/a")
    assert changes(service, agent, project)["next"] == cursor
    pages_at(service, project, b=0)
    assert changed(service, agent, project, cursor) == "b"


def test_revisions_from_before_project_positions_are_numbered(setup):  # noqa: F811
    client, service, alpha = setup
    beta = client.post("/api/projects", json={"name": "Beta"}).json()["id"]
    for project, name in ((alpha, "a"), (beta, "b"), (alpha, "c")):
        service.call(
            "create_page", OWNER, project_id=project, concept_id=f"concepts/{name}", markdown=page(name)
        )
    _, agent = connect(client)
    before = changes(service, agent, alpha)
    store = service.store
    with store.sql() as db:
        db.execute("DROP INDEX IF EXISTS revisions_position")
        db.execute("ALTER TABLE revisions DROP COLUMN position")
        db.execute("DROP TABLE revision_positions")
        store._number_revisions(db)
    assert changes(service, agent, alpha) == before
    assert [i["seq"] for i in before["items"]] == [1, 2]
    pages_at(service, beta, d=0)
    assert [i["seq"] for i in changes(service, agent, beta)["items"]][-1] == 2
