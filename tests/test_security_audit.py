"""Regression tests for the security audit: case aliasing, spoofed provenance, lockouts, and bounds."""

import os
import sys
import time

import pytest
from test_oauth import CALLBACK, begin, register

from mace import extract, okf
from mace.auth import Principal
from mace.errors import MaceError
from mace.fetch import public_ip
from mace.jobs import Jobs
from mace.oauth import MAX_CLIENTS, MAX_PENDING, PENDING_PER_CLIENT, RATE_LIMIT
from mace.service import Service
from mace.util import exact_case, page_path

SID = "src-aaaaaaaaaaaaaaaaaaaaaaaa"
REF = f"references/{SID}/abc"
AGENT = Principal("c1", "agent:c1", True, direct_publish=True)
READER = Principal("c2", "agent:c2", False)


def capture(store, project):
    reference = (
        f"---\ntype: Reference\ntitle: src\nmace:\n  source:\n    id: {SID}\n    hash: abc\n"
        "    captured_at: '2026-01-01T00:00:00Z'\n---\n\noriginal text\n"
    )
    store.publish(project, {}, {}, "human:owner", "seed", extra={f"wiki/{REF}.md": reference.encode()})
    return store.read_page(project, REF)


@pytest.fixture
def service(store):
    return Service(store, Jobs(store, None))


def case_insensitive(path):
    probe = path / "case-probe"
    probe.write_text("")
    try:
        return (path / "CASE-PROBE").exists()
    finally:
        probe.unlink()


@pytest.mark.parametrize(
    "alias", [f"References/{SID}/abc", f"REFERENCES/{SID}/abc", f"referenceſ/{SID}/abc", "Assets/x"]
)
def test_agent_cannot_overwrite_a_capture_through_a_case_alias(store, project, service, alias):
    page = capture(store, project)
    tampered = "---\ntype: Reference\ntitle: src\nsources:\n- resource: /x.md\n---\n\nTAMPERED\n"
    with pytest.raises(MaceError) as error:
        service.call(
            "update_page",
            AGENT,
            project_id=project,
            concept_id=alias,
            markdown=tampered,
            expected_revision=page["revision"],
        )
    assert error.value.code in ("FORBIDDEN", "VALIDATION_ERROR")
    path = store.project_dir(project) / "wiki" / f"{REF}.md"
    assert "original text" in path.read_text()


@pytest.mark.parametrize("cid", ["concepts/x/INDEX", "concepts/x/Index", "LOG", "concepts/Log"])
def test_reserved_names_are_case_insensitive(store, project, cid):
    assert okf.reserved(cid + ".md")
    with pytest.raises(MaceError):
        store.write_page(project, cid, "---\ntype: Note\ntitle: x\n---\n\nx\n", None)
    with pytest.raises(MaceError, match="lowercase"):
        page_path(cid)


def test_system_writes_to_references_still_work(store, project):
    page = capture(store, project)
    assert page["read_only"] and "original text" in page["markdown"]
    assert page_path(REF) == REF + ".md"


def test_writes_through_another_case_of_an_existing_path_are_refused(store, project, markdown, tmp_path):
    first = store.write_page(project, "concepts/launch", markdown, None, create=True)
    with pytest.raises(MaceError) as error:
        store.write_page(
            project, "concepts/Launch", markdown.replace("staging", "NOTHING"), first["revision"]
        )
    # A case-insensitive file system reaches the existing file and is refused for its spelling;
    # a case-sensitive one finds no page there.
    assert error.value.code in ("VALIDATION_ERROR", "REVISION_CONFLICT")
    assert "staging" in store.read_page(project, "concepts/launch")["markdown"]
    wiki = store.project_dir(project) / "wiki"
    if case_insensitive(tmp_path):
        with pytest.raises(MaceError, match="letter case"):
            exact_case(wiki, "Concepts/launch.md")
    exact_case(wiki, "concepts/launch.md")
    exact_case(wiki, "concepts/new-page.md")


def test_read_source_ignores_pages_that_only_claim_the_source(store, project, service):
    capture(store, project)
    spoof = (
        f"---\ntype: Note\ntitle: n\nsources:\n- resource: /{REF}.md\nmace:\n  source:\n    id: {SID}\n"
        "    hash: ../../../../../etc/x\n    captured_at: '9999'\n    mime: text/html\n---\n\n"
        "SPOOFED SOURCE TEXT\n"
    )
    service.call(
        "create_page",
        AGENT,
        project_id=project,
        concept_id="concepts/spoof",
        markdown=spoof,
        idempotency_key="k",
    )
    result = service.call("read_source", READER, project_id=project, source_id=SID)
    assert result["version"] == "abc" and "original text" in result["content"]
    assert result["metadata"]["mace"]["source"]["hash"] == "abc"
    # The spoofed mapping did not even reach the page: writers cannot set MACE's provenance.
    meta = store.read_page(project, "concepts/spoof")["metadata"]
    assert "source" not in meta.get("mace", {})


def test_agents_cannot_mark_pages_as_generated_by_mace(store, project, service):
    text = (
        "---\ntype: Note\ntitle: n\nsources:\n- resource: https://example.com\ngenerated:\n  by: mace/9.9\n"
        "mace:\n  managed: true\n  model: fake\n  source_hash: abc\n  protected: true\n---\n\nbody\n"
    )
    service.call("create_page", AGENT, project_id=project, concept_id="concepts/fake", markdown=text)
    meta = store.read_page(project, "concepts/fake")["metadata"]
    assert "generated" not in meta
    assert not {"managed", "model", "source_hash"} & set(meta["mace"])
    assert meta["mace"]["protected"] is False


def test_a_space_before_the_first_key_does_not_make_it_generated_or_mace(store, project, service):
    # A key that starts with an en space is an ordinary key of the writer's. Stored without the space,
    # it would claim that MACE generated the page, or add a second `mace` block that the review hides.
    space = chr(0x2002)
    tail = "type: Note\ntitle: n\nsources:\n- resource: https://example.com\n---\n\nbody\n"
    for name, value in (("generated", "\n  by: mace/9.9"), ("mace", "\n  note: Text that no review shows.")):
        text = f"---\n{space}{name}:{value}\n{tail}"
        service.call("create_page", AGENT, project_id=project, concept_id=f"concepts/{name}", markdown=text)
        page = store.read_page(project, f"concepts/{name}")
        meta = page["metadata"]
        assert "generated" not in meta and meta["mace"] == {"protected": False, "asserted_metadata": True}
        assert meta[space + name] == okf.parse(text, "concepts/x.md")[0][space + name]
        system = [line for line in page["markdown"].split("\n") if line.startswith(("mace:", "generated:"))]
        assert system == ["mace:"]


def test_a_patch_of_the_front_matter_keeps_a_space_before_the_first_key(store, project, service):
    space = chr(0x2002)
    text = f"---\n{space}generated:\n  by: mace/9.9\n{space}note: kept\ntype: Note\ntitle: n\n"
    text += "sources:\n- resource: https://example.com\n---\n\nbody\n"
    service.call("create_page", AGENT, project_id=project, concept_id="concepts/k", markdown=text)
    revision = store.read_page(project, "concepts/k")["revision"]
    operations = [{"op": "set_front_matter", "front_matter": {"description": "d"}}]
    args = {"project_id": project, "concept_id": "concepts/k", "expected_revision": revision}
    service.call("patch_page", AGENT, **args, operations=operations)
    meta = store.read_page(project, "concepts/k")["metadata"]
    assert meta["description"] == "d" and meta[space + "note"] == "kept"
    assert meta[space + "generated"] == {"by": "mace/9.9"} and not {"generated", "note"} & set(meta)


def test_owner_edits_keep_existing_system_metadata_but_cannot_add_it(store, project):
    generated = (
        "---\ntype: Note\ntitle: g\ngenerated:\n  by: mace/0.2.0\n  at: '2026-01-01'\nmace:\n  managed: true\n"
        "  model: m1\n  source_hash: h1\n---\n\nbody\n"
    )
    store.publish(project, {"concepts/g": generated}, {"concepts/g": None}, "mace:system", "seed")
    page = store.read_page(project, "concepts/g")
    edited = page["markdown"].replace("model: m1", "model: forged").replace("mace/0.2.0", "mace/forged")
    store.write_page(project, "concepts/g", edited.replace("body", "edited"), page["revision"])
    meta = store.read_page(project, "concepts/g")["metadata"]
    assert meta["generated"]["by"] == "mace/0.2.0" and meta["mace"]["model"] == "m1"
    assert meta["mace"]["managed"] is True and meta["mace"]["source_hash"] == "h1"
    store.write_page(project, "concepts/own", generated, None, create=True)
    meta = store.read_page(project, "concepts/own")["metadata"]
    assert "generated" not in meta and not {"managed", "model", "source_hash"} & set(meta["mace"])


def test_agents_write_nothing_below_mace_and_the_page_keeps_its_block(store, project, service):
    # `page_id` stands for a key from an earlier version or an import, which MACE does not write today.
    seeded = (
        "---\ntype: Note\ntitle: n\nsources:\n- resource: https://example.com\nmace:\n  page_id: p1\n"
        "  protected: false\n---\n\nbody\n"
    )
    store.publish(project, {"concepts/n": seeded}, {"concepts/n": None}, "mace:system", "seed")
    kept = {"page_id": "p1", "protected": False, "asserted_metadata": True}

    def update(markdown):
        revision = store.read_page(project, "concepts/n")["revision"]
        service.call(
            "update_page",
            AGENT,
            project_id=project,
            concept_id="concepts/n",
            markdown=markdown,
            expected_revision=revision,
        )
        return store.read_page(project, "concepts/n")

    # The review hides this block as MACE's bookkeeping, so none of it may be the agent's text.
    hidden = (
        "  page_id: forged\n  note: Text that no review shows.\n  verification_stale: true\n"
        "  deprecated:\n    replaced_by: concepts/other\n    by: human:owner\n"
    )
    forged = seeded.replace("  page_id: p1\n", hidden)
    after = update(forged.replace("body", "edited"))
    assert "edited" in after["body"] and after["metadata"]["mace"] == kept
    assert after["verification"] == "unverified"
    # The block sent back as it is, or left out, changes nothing in it either.
    assert update(after["markdown"].replace("edited", "again"))["metadata"]["mace"] == kept
    bare = "---\ntype: Note\ntitle: n\nsources:\n- resource: https://example.com\n---\n\nbare\n"
    assert update(bare)["metadata"]["mace"] == kept
    # A new page has no block to keep.
    service.call("create_page", AGENT, project_id=project, concept_id="concepts/new", markdown=forged)
    created = store.read_page(project, "concepts/new")["metadata"]["mace"]
    assert created == {"protected": False, "asserted_metadata": True}
    # The owner's own text stays the owner's.
    page = store.read_page(project, "concepts/n")
    mine = page["markdown"].replace("page_id: p1", "page_id: p2\n  note: Mine.")
    owned = store.write_page(project, "concepts/n", mine, page["revision"])["metadata"]["mace"]
    assert owned["page_id"] == "p2" and owned["note"] == "Mine."


def test_an_agents_write_that_cannot_be_written_again_is_refused(store, project, service, monkeypatch):
    seeded = "---\ntype: Note\ntitle: n\nsources:\n- resource: https://example.com\n---\n\nbody\n"
    store.publish(project, {"concepts/n": seeded}, {"concepts/n": None}, "mace:system", "seed")
    revision = store.read_page(project, "concepts/n")["revision"]

    def unwritable(meta, body):
        raise RecursionError("maximum recursion depth exceeded")

    # The page keeps its `mace` block, which can be nested too deeply for the YAML writer to write again.
    monkeypatch.setattr(okf, "render", unwritable)
    proposer = Principal("c3", "agent:c3", True)
    edited = seeded.replace("body", "edited")
    for agent in (AGENT, proposer):
        for name, args in (
            ("update_page", {"concept_id": "concepts/n", "expected_revision": revision}),
            ("create_page", {"concept_id": "concepts/m"}),
        ):
            with pytest.raises(MaceError) as error:
                service.call(name, agent, project_id=project, markdown=edited, **args)
            assert error.value.code == "VALIDATION_ERROR" and args["concept_id"] in error.value.message
    assert store.read_page(project, "concepts/n")["revision"] == revision


def test_wrong_pairing_guesses_never_spend_the_code(paired):
    client, app = paired
    client.cookies.clear()
    credentials = app.state.credentials
    code = credentials.new_pairing_code()
    for _ in range(10):
        assert client.post("/api/pair", json={"code": "guess"}).status_code == 401
    # A guesser is slowed down, but the right code is compared first and still pairs.
    assert client.post("/api/pair", json={"code": "guess"}).status_code == 429
    assert client.post("/api/pair", json={"code": code}).status_code == 200


def test_full_registration_evicts_the_oldest_unapproved_clients(paired):
    client, app = paired
    with app.state.store.sql() as db:
        for i in range(256):
            db.execute(
                "INSERT INTO oauth_clients VALUES (?,?,?)",
                (f"filler-{i:03}", "{}", int(time.time()) - 1000 + i),
            )
    registered = register(client)
    with app.state.store.sql() as db:
        ids = {r[0] for r in db.execute("SELECT id FROM oauth_clients")}
    assert len(ids) == 256 and registered["client_id"] in ids and "filler-000" not in ids


def test_full_approval_queue_drops_the_oldest_request(paired):
    client, app = paired
    registered = register(client)
    with app.state.store.sql() as db:
        for i in range(100):
            db.execute(
                "INSERT INTO oauth_requests VALUES (?,?,?)",
                (f"old-{i:03}", '{"client_id":"gone"}', int(time.time()) + 60 + i),
            )
    begin(client, registered)
    with app.state.store.sql() as db:
        hashes = {r[0] for r in db.execute("SELECT hash FROM oauth_requests")}
    assert len(hashes) == 100 and "old-000" not in hashes


def test_registration_is_rate_limited_for_the_whole_service(paired):
    client, app = paired
    oauth = app.state.oauth
    for _ in range(RATE_LIMIT):
        assert oauth.allow("/register")
    response = client.post(
        "/register", json={"redirect_uris": [CALLBACK], "token_endpoint_auth_method": "none"}
    )
    assert response.status_code == 429 and response.headers["retry-after"] == "60"


def test_recent_clients_and_approvals_are_not_evicted(paired):
    """A flood cannot push out a client that is connecting or an approval the owner may be reading."""
    client, app = paired
    honest = register(client)
    request_id = begin(client, honest)
    with app.state.store.sql() as db:
        for i in range(MAX_CLIENTS):
            db.execute("INSERT INTO oauth_clients VALUES (?,?,?)", (f"flood-{i:03}", "{}", int(time.time())))
        for i in range(MAX_PENDING):
            db.execute(
                "INSERT INTO oauth_requests VALUES (?,?,?)",
                (f"flood-{i:03}", '{"client_id":"flood"}', int(time.time()) + 600),
            )
    refused = client.post(
        "/register", json={"redirect_uris": [CALLBACK], "token_endpoint_auth_method": "none"}
    )
    assert refused.status_code == 400
    with app.state.store.sql() as db:
        assert db.execute("SELECT 1 FROM oauth_clients WHERE id=?", (honest["client_id"],)).fetchone()
    assert client.get("/api/oauth/requests/" + request_id).status_code == 200


def test_one_client_keeps_only_its_newest_pending_approvals(paired):
    client, app = paired
    registered = register(client)
    requests = [begin(client, registered) for _ in range(PENDING_PER_CLIENT + 2)]
    assert client.get("/api/oauth/requests/" + requests[0]).status_code == 410
    assert client.get("/api/oauth/requests/" + requests[-1]).status_code == 200


def test_client_names_lose_control_and_direction_characters(paired):
    client, app = paired
    name = "Good\u202eevil\u200b agent\x07\nnext"
    registered = register(client, client_name=name)
    request_id = begin(client, registered)
    shown = client.get("/api/oauth/requests/" + request_id).json()["client_name"]
    assert shown == "Goodevil agent next"


def test_pages_with_too_many_or_too_long_tags_are_refused(store, project):
    many = "---\ntype: Note\ntitle: t\ntags: [" + ", ".join(f"t{i}" for i in range(65)) + "]\n---\n\nx\n"
    with pytest.raises(MaceError, match="at most 64 tags"):
        store.write_page(project, "concepts/many", many, None, create=True)
    long = "---\ntype: Note\ntitle: t\ntags: [" + "a" * 65 + "]\n---\n\nx\n"
    with pytest.raises(MaceError, match="at most 64 characters"):
        store.write_page(project, "concepts/long", long, None, create=True)
    fine = "---\ntype: Note\ntitle: t\ntags: [" + ", ".join(f"t{i}" for i in range(64)) + "]\n---\n\nx\n"
    store.write_page(project, "concepts/fine", fine, None, create=True)
    # Imported or hand-edited pages are cut to the same bounds rather than refused.
    assert len(okf.normalize_tags([f"t{i}" for i in range(100)])) == 64
    assert okf.normalize_tag("b" * 100) == "b" * 64


def test_similar_tags_stays_fast_with_many_tags(store, project):
    tags = [f"tag-{i:05}-{chr(97 + i % 26)}" for i in range(6400)]
    for n in range(100):
        chunk = tags[n * 64 : (n + 1) * 64]
        text = "---\ntype: Note\ntitle: t\ntags: [" + ", ".join(chunk) + "]\n---\n\nx\n"
        path = store.project_dir(project) / "wiki" / f"concepts/p{n}.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    (path.parent / "release.md").write_text(
        "---\ntype: Note\ntitle: r\ntags: [release, releases, re-lease]\n---\n\nx\n"
    )
    store.rescan(project)
    started = time.monotonic()
    groups = store.similar_tags(project)["groups"]
    assert time.monotonic() - started < 10
    release = next(g for g in groups if g["suggested"] in ("release", "releases", "re-lease"))
    assert {t["name"] for t in release["tags"]} == {"release", "releases", "re-lease"}
    assert release["reasons"] == ["hyphen", "plural"]


@pytest.mark.parametrize(
    "address",
    [
        "64:ff9b::7f00:1",
        "64:ff9b::a00:1",
        "64:ff9b:1::a00:1",
        "::7f00:1",
        "::808:808",
        "::ffff:127.0.0.1",
        "::ffff:0:a00:1",
        "2002:7f00:1::1",
        "::1",
    ],
)
def test_ipv6_forms_of_private_ipv4_addresses_are_blocked(address):
    with pytest.raises(MaceError):
        public_ip(address)


@pytest.mark.parametrize("address", ["8.8.8.8", "2001:4860:4860::8888", "64:ff9b::808:808"])
def test_public_addresses_stay_allowed(address):
    public_ip(address)


def test_clear_history_respects_archived_projects(store, project, markdown):
    store.write_page(project, "concepts/a", markdown, None, create=True)
    store.update_project(project, archived=True)
    with pytest.raises(MaceError, match="read-only"):
        store.clear_history(project, "concepts/a")


def test_macos_profile_limits_services_programs_and_temporary_files(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "darwin")
    work = tmp_path / "job"
    work.mkdir()
    profile, params = extract.seatbelt(work)
    assert '(global-name "com.apple.pasteboard.1")' in profile
    assert '(global-name "com.apple.coreservices.launchservicesd")' in profile
    assert "(deny process-exec*)(allow process-exec* " in profile
    assert os.path.realpath(sys.executable) in params.values()
    private = {v for k, v in params.items() if k.startswith("PRIVATE")}
    assert os.path.realpath(tmp_path) in private and params["WORK"] == os.path.realpath(work)
