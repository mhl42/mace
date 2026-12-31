"""JSON Schemas of the structured results of MACE's MCP tools (their outputSchema).

Results may carry more properties than a schema names: the schemas state what an agent can rely
on. tests/test_mcp_contract.py checks real results against them.
"""

STR = {"type": "string"}
INT = {"type": "integer"}
BOOL = {"type": "boolean"}
NUM = {"type": "number"}
ANY = {}
NSTR = {"type": ["string", "null"]}
CURSOR = {"type": ["string", "null"], "description": "Pass as cursor for the next page; null on the last."}


def obj(required=(), **properties):
    return {"type": "object", "properties": properties, "required": list(required)}


def arr(items):
    return {"type": "array", "items": items}


def page_of(item, *required, **properties):
    """A paginated listing: items and next_cursor."""
    return obj(["items", "next_cursor", *required], items=arr(item), next_cursor=CURSOR, **properties)


PROJECT = obj(
    ["id", "name", "archived", "revision", "page_count", "source_count"],
    id=STR,
    name=STR,
    description=STR,
    archived=BOOL,
    created_at=STR,
    updated_at=STR,
    revision=STR,
    page_count=INT,
    source_count=INT,
    connected={**BOOL, "description": "Whether the project connects with other projects."},
)

PAGE = obj(
    ["project_id", "concept_id", "revision", "title", "type", "tags", "status"],
    project_id=STR,
    concept_id=STR,
    revision=STR,
    title=STR,
    type=STR,
    description=STR,
    tags=arr(ANY),
    protected=BOOL,
    status=STR,
    replaced_by={**NSTR, "description": "The page that replaces this out-of-date page."},
    verification=STR,
    support={"type": ["string", "null"], "enum": ["supported", "partial", "unsupported", None]},
    uncited_blocks={"type": ["integer", "null"]},
)

SEARCH_HIT = {
    **PAGE,
    "properties": {
        **PAGE["properties"],
        "excerpt": STR,
        "rank": NUM,
        "project_name": {**STR, "description": "Present in searches across projects."},
    },
}

OUT_OF_DATE = {
    **arr(obj(["concept_id", "replaced_by"], concept_id=STR, title=STR, replaced_by=STR, project_id=STR)),
    "description": "Out-of-date pages that matched and were left out, with the pages that replace them.",
}

CONFLICT_SIDE = obj(
    ["project_id", "concept_id"],
    project_id=STR,
    project_name=STR,
    concept_id=STR,
    title=STR,
    claim=STR,
    source_date={"type": ["string", "null"]},
    primary={"type": ["boolean", "null"]},
)

CONFLICT = obj(
    ["id", "topic", "status", "suggestion", "rule", "a", "b"],
    id=STR,
    topic=STR,
    topic_key=STR,
    status={"type": "string", "enum": ["open", "resolved", "scoped"]},
    summary=STR,
    suggestion=STR,
    rule=STR,
    scope_note=STR,
    a=CONFLICT_SIDE,
    b=CONFLICT_SIDE,
    resolution=ANY,
    proposals=arr(ANY),
    created_at=NSTR,
)

JOB = obj(
    ["id", "project_id", "state"],
    id=STR,
    project_id=STR,
    kind=STR,
    title=STR,
    state={
        **STR,
        "description": "queued, waiting, capturing, extracting, synthesizing, validating, publishing, "
        "needs_review, completed, failed or cancelled.",
    },
    stage=STR,
    actor=STR,
    created_at=STR,
    updated_at=STR,
    pages=arr(STR),
    warnings=arr(ANY),
    error=ANY,
)

JOB_SUMMARY = obj(
    ["id", "state", "title", "kind", "created_at"],
    id=STR,
    kind=STR,
    title=STR,
    state=STR,
    stage=NSTR,
    actor=STR,
    created_at=STR,
    updated_at=NSTR,
    pages=arr(STR),
    error_code=NSTR,
)

GRAPH_NODE = obj(
    ["id", "kind", "title", "degree"],
    id=STR,
    kind={"type": "string", "enum": ["page", "source"]},
    title=STR,
    folder=STR,
    tags=arr(ANY),
    evidence={"type": ["string", "null"]},
    status=STR,
    summary=STR,
    degree=INT,
    project_id=STR,
    project_name=STR,
    concept_id=STR,
)

GRAPH_EDGE = obj(["source", "target", "kind"], source=STR, target=STR, kind=STR, relation=STR)

VAULT_REQUEST = obj(
    ["request_id", "status"],
    request_id=STR,
    status=STR,
    owner_action=STR,
    expires_in=INT,
    limits=obj(),
)

TOPIC_PAGE = obj(["concept_id", "title"], concept_id=STR, title=STR, summary=STR)

INBOXES = arr(obj(["name", "agent", "listening"], name=STR, agent=STR, listening=BOOL))

OUTPUT = {
    "list_projects": page_of(PROJECT),
    "get_project": PROJECT,
    "list_pages": page_of(PAGE, "project_id", project_id=STR),
    "list_tags": obj(
        ["project_id", "tags", "types"],
        project_id=STR,
        tags=arr(obj(["name", "count"], name=STR, count=INT)),
        types=arr(obj(["name", "count"], name=STR, count=INT)),
    ),
    "read_page": {
        **PAGE,
        "required": [*PAGE["required"], "markdown", "body", "sources", "links", "backlinks", "warnings"],
        "properties": {
            **PAGE["properties"],
            "markdown": STR,
            "body": STR,
            "metadata": obj(),
            "sources": arr(obj()),
            "links": arr(STR),
            "backlinks": arr(STR),
            "verified_by": NSTR,
            "verified_at": NSTR,
            "verification_asserted": BOOL,
            "uncited": arr(obj(["start_line", "end_line"], start_line=INT, end_line=INT, excerpt=STR)),
            "warnings": arr(STR),
            "read_only": BOOL,
            "cross_links": arr(obj(["href", "state"], href=STR, state=STR)),
            "part": obj(
                ["outline", "total_lines", "start_line", "end_line", "truncated"],
                outline=arr(
                    obj(
                        ["level", "text", "path", "start_line", "end_line"],
                        level=INT,
                        text=STR,
                        path=STR,
                        start_line=INT,
                        end_line=INT,
                    )
                ),
                total_lines=INT,
                section=STR,
                start_line=INT,
                end_line=INT,
                truncated=BOOL,
                next_lines=STR,
            ),
        },
    },
    "search": page_of(SEARCH_HIT, "project_id", project_id=STR, projects=arr(STR), out_of_date=OUT_OF_DATE),
    "get_context": obj(
        ["project_id", "query", "passages", "tokenizer", "token_count", "truncated"],
        project_id=STR,
        query=STR,
        projects=arr(obj(["project_id"], project_id=STR, project_name=STR)),
        passages=arr(
            obj(
                ["concept_id", "markdown"],
                concept_id=STR,
                heading=STR,
                markdown=STR,
                sources=arr(obj()),
                warnings=arr(STR),
                project_id=STR,
                project_name=STR,
            )
        ),
        tokenizer=STR,
        token_count=INT,
        truncated=BOOL,
        conflicts=arr(CONFLICT),
        out_of_date=OUT_OF_DATE,
    ),
    "get_graph": obj(
        ["project_id", "nodes", "edges", "truncated"],
        project_id=STR,
        nodes=arr(GRAPH_NODE),
        edges=arr(GRAPH_EDGE),
        truncated=BOOL,
        total_nodes={**INT, "description": "Nodes before max_nodes was applied."},
    ),
    "get_workspace_graph": obj(
        ["projects", "nodes", "edges", "truncated"],
        projects=arr(obj(["project_id", "project_name"], project_id=STR, project_name=STR)),
        nodes=arr(GRAPH_NODE),
        edges=arr(GRAPH_EDGE),
        truncated=BOOL,
        total_nodes=INT,
    ),
    "list_connections": obj(
        ["project_id", "concept_id", "items", "conflicts"],
        project_id=STR,
        concept_id=STR,
        items=arr(
            obj(
                ["id", "relation", "topic", "page"],
                id=STR,
                relation=STR,
                direction=STR,
                topic=STR,
                quote=STR,
                page=obj(
                    ["project_id", "concept_id"],
                    project_id=STR,
                    project_name=STR,
                    concept_id=STR,
                    title=STR,
                    quote=STR,
                ),
            )
        ),
        conflicts=arr(CONFLICT),
    ),
    "list_topics": page_of(
        obj(
            ["topic", "key", "connections", "projects"],
            topic=STR,
            key=STR,
            connections=INT,
            projects=arr(
                obj(["project_id", "pages"], project_id=STR, project_name=STR, pages=INT),
            ),
        )
    ),
    "get_topic": obj(
        ["topic", "key", "projects", "conflicts", "next_cursor"],
        topic=STR,
        key=STR,
        connections=INT,
        projects=arr(obj(["project_id", "pages"], project_id=STR, project_name=STR, pages=arr(TOPIC_PAGE))),
        conflicts=arr(CONFLICT),
        next_cursor=CURSOR,
    ),
    "list_conflicts": page_of(CONFLICT),
    "list_sources": page_of(
        obj(
            ["source_id", "versions"],
            source_id=STR,
            title=STR,
            origin=NSTR,
            kind=STR,
            versions=arr(obj()),
        ),
        "project_id",
        project_id=STR,
    ),
    "read_source": obj(
        ["project_id", "source_id", "content", "truncated", "sections", "version"],
        project_id=STR,
        source_id=STR,
        metadata=obj(),
        content=STR,
        truncated=BOOL,
        sections=INT,
        version=STR,
    ),
    "list_jobs": page_of(JOB_SUMMARY, "project_id", project_id=STR),
    "list_reviews": obj(
        ["project_id", "items"],
        project_id=STR,
        items=arr(
            obj(
                ["kind", "id", "title", "pages", "proposed_by", "created_at"],
                kind={
                    "type": "string",
                    "description": "job: a synthesis or merge proposal; page_edit: a page change MACE proposed.",
                },
                id=STR,
                job_id=STR,
                job_kind=STR,
                title=STR,
                pages=arr(STR),
                retired=arr(STR),
                proposed_by=STR,
                created_at=STR,
                outdated=BOOL,
            )
        ),
    ),
    "recent_changes": obj(
        ["project_id", "items", "next", "more", "waiting"],
        project_id=STR,
        items=arr(
            obj(
                ["seq", "concept_id", "title", "change", "at", "actor"],
                seq={"type": "integer", "description": "The change's position among this project's changes."},
                concept_id=STR,
                title=STR,
                change={"type": "string", "enum": ["created", "changed", "deleted"]},
                at=STR,
                actor=STR,
                actor_label=NSTR,
                message=STR,
                revision=NSTR,
            )
        ),
        next={
            "type": "string",
            "description": "An opaque cursor for this project. Pass as since next time: changes after this one.",
        },
        more=BOOL,
        waiting=arr(
            obj(["id", "title", "pages"], id=STR, title=STR, pages=arr(STR), proposed_by=STR, created_at=STR)
        ),
    ),
    "get_job": JOB,
    "cancel_job": JOB,
    "ingest_url": JOB,
    "ingest_text": JOB,
    "create_upload": obj(
        ("project_id", "filename", "upload_url", "method", "max_bytes", "expires_at", "command", "next"),
        project_id=STR,
        filename=STR,
        upload_url=STR,
        method={"const": "PUT"},
        max_bytes=INT,
        expires_at=STR,
        command=STR,
        next=STR,
    ),
    "ingest_texts": obj(
        ["project_id", "items"],
        project_id=STR,
        items=arr(
            obj(
                ["index"],
                index=INT,
                job_id=STR,
                state=STR,
                error=obj(["code", "message"], code=STR, message=STR),
            )
        ),
    ),
    "suggest_merges": JOB,
    "request_vault_access": VAULT_REQUEST,
    "request_vault_import": VAULT_REQUEST,
    "collect_vault_response": obj(["status"], status=STR, payload=obj()),
    "open_inbox": obj(
        ["project_id", "inbox", "wake_url", "others", "next"],
        project_id=STR,
        inbox=STR,
        wake_url={**STR, "description": "For the mace-messages plugin on this computer only."},
        others=INBOXES,
        next=STR,
    ),
    "close_inbox": obj(["project_id", "inbox", "closed"], project_id=STR, inbox=STR, closed=BOOL),
    "send_message": obj(
        ["project_id", "to", "listening", "next"],
        project_id=STR,
        to=STR,
        listening={**BOOL, "description": "Whether that chat can be told now."},
        next=STR,
    ),
    "read_messages": obj(
        ["project_id", "inbox", "messages", "more", "rules", "others"],
        project_id=STR,
        inbox=STR,
        messages=arr(
            obj(
                ["from", "agent", "text", "interrupt", "sent_at"],
                **{"from": {**STR, "description": "The sender's inbox: answer to it."}},
                agent={**STR, "description": "The sender's connection, as the owner sees it."},
                text=STR,
                interrupt=BOOL,
                sent_at=STR,
            )
        ),
        more=BOOL,
        rules=STR,
        others=INBOXES,
    ),
}
# An agent's page change waits for the owner's review: the job, with a summary instead of page text.
PROPOSAL = {
    **JOB,
    "required": [*JOB["required"], "job_id"],
    "properties": {
        **JOB["properties"],
        "job_id": STR,
        "summary": obj(
            ["pages"],
            pages=arr(STR),
            retired=ANY,
            decided=INT,
            units=INT,
        ),
        "agent_change": obj(
            ["action", "concept_id"],
            action={"type": "string", "enum": ["create", "update", "move", "delete", "deprecate"]},
            concept_id=STR,
            new_concept_id=STR,
            replaced_by={**NSTR, "description": "For deprecate: the page that replaces it."},
            reason=STR,
        ),
    },
}
PUBLISHED = {
    **OUTPUT["read_page"],
    "properties": {
        **OUTPUT["read_page"]["properties"],
        "state": {"const": "published", "description": "Published directly; the owner allowed it."},
    },
}
# A page write is a proposal (state needs_review), or the page as read_page gives it when the
# connection may publish directly or the owner writes.
OUTPUT["create_page"] = OUTPUT["update_page"] = {"type": "object", "anyOf": [PROPOSAL, PUBLISHED]}
OUTPUT["propose_page_move"] = OUTPUT["propose_page_delete"] = OUTPUT["propose_page_deprecate"] = PROPOSAL
OUTPUT["patch_page"] = {
    **OUTPUT["update_page"],
    "properties": {"patch": obj(["lines_added", "lines_removed"], lines_added=INT, lines_removed=INT)},
}
OUTPUT["get_job"] = OUTPUT["suggest_merges"] = OUTPUT["cancel_job"] = {
    **JOB,
    "properties": {**JOB["properties"], "job_id": STR, "summary": PROPOSAL["properties"]["summary"]},
}
