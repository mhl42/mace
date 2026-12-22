"""OAuth errors that the provider raises while it holds the database.

The SDK errors are frozen dataclasses. The context manager of the database cannot attach a
traceback to one, so an error raised inside it left as FrozenInstanceError and HTTP 500.
"""

import time

import pytest
from mcp.server.auth.provider import TokenError
from test_oauth import CALLBACK, RESOURCE, approve, begin, exchange, register

from mace.oauth import MAX_CLIENTS, READ


def test_registration_limit_answers_with_a_registration_error(client):
    """When the registry is full, clients that the owner never approved make room. When every
    client has a grant, nothing can make room, and the registration is refused."""
    with client.app.state.store.sql() as db:
        db.executemany(
            "INSERT INTO oauth_clients VALUES (?,?,?)",
            [(f"filler-{i}", "{}", int(time.time())) for i in range(MAX_CLIENTS)],
        )
        db.executemany(
            "INSERT INTO oauth_grants(id,client,resource) VALUES (?,?,?)",
            [(f"grant-{i}", f"filler-{i}", RESOURCE) for i in range(MAX_CLIENTS)],
        )
    refused = client.post(
        "/register",
        json={
            "redirect_uris": [CALLBACK],
            "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code"],
        },
    )
    assert refused.status_code == 400, refused.text
    assert refused.json() == {
        "error": "invalid_client_metadata",
        "error_description": "Too many registered OAuth clients.",
    }


async def test_exchange_after_revocation_raises_the_token_error(client):
    """Revocation between the load and the exchange of a code or a refresh token."""
    oauth = client.app.state.oauth
    app = register(client)
    registered = await oauth.get_client(app["client_id"])
    code = approve(client, begin(client, app))
    loaded = await oauth.load_authorization_code(registered, code)
    tokens = exchange(client, app, approve(client, begin(client, app))).json()
    refresh = await oauth.load_refresh_token(registered, tokens["refresh_token"])
    for connection in client.get("/api/clients").json()["items"]:
        client.delete("/api/clients/" + connection["id"])
    with pytest.raises(TokenError) as error:
        await oauth.exchange_authorization_code(registered, loaded)
    assert error.value.error == "invalid_grant"
    with pytest.raises(TokenError) as error:
        await oauth.exchange_refresh_token(registered, refresh, [READ])
    assert error.value.error == "invalid_grant"
