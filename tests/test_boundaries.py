import asyncio
import io
import socket
import subprocess
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor

import pytest

from mace.archives import import_project
from mace.errors import MaceError
from mace.extract import converter_command
from mace.fetch import PublicResolver
from mace.util import dumps


async def test_dns_mixed_public_private_is_rejected(monkeypatch):
    async def addresses(*args, **kwargs):
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443)),
        ]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", addresses)
    with pytest.raises(MaceError):
        await PublicResolver().resolve("mixed.example", 443)


async def test_resolver_returns_pinned_numeric_destinations(monkeypatch):
    async def addresses(*args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))]

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", addresses)
    result = await PublicResolver().resolve("public.example", 443)
    assert result[0]["host"] == "8.8.8.8"
    assert result[0]["flags"] == socket.AI_NUMERICHOST


@pytest.mark.parametrize("child", [False, True])
def test_kernel_denies_converter_network(child):
    # The listener proves a refusal came from isolation, not an unreachable host.
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        probe = f"import socket; socket.create_connection({listener.getsockname()!r}, timeout=2)"
        if child:
            probe = (
                "import subprocess, sys; "
                f"sys.exit(subprocess.run([sys.executable, '-c', {probe!r}]).returncode)"
            )
        code = "from mace.extract import sandbox_limits; sandbox_limits(); " + probe
        p = subprocess.run(converter_command([sys.executable, "-c", code]), capture_output=True, text=True)
    assert p.returncode != 0
    assert "PermissionError" in p.stderr, p.stderr


def test_archive_tamper_and_symlinks(store):
    for symlink in (False, True):
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:
            if symlink:
                info = zipfile.ZipInfo("escape")
                info.create_system = 3
                info.external_attr = 0o120777 << 16
                z.writestr(info, "/tmp")
            else:
                z.writestr("a.md", "---\ntype: Concept\n---\nTampered")
                z.writestr("mace-manifest.json", dumps({"format": "okf", "files": {"a.md": "wrong"}}))
        with pytest.raises(MaceError):
            import_project(store, b.getvalue())


def test_two_concurrent_mcp_clients_and_modern_call(client, markdown):
    store = client.app.state.store
    p = store.create_project("Concurrent")["id"]
    store.write_page(p, "concepts/launch", markdown, None, create=True)
    tokens = [client.post("/api/clients", json={"label": f"Reader {i}"}).json()["token"] for i in range(2)]

    def call(token):
        result = client.post(
            "/mcp",
            headers={
                "Authorization": "Bearer " + token,
                "Accept": "application/json, text/event-stream",
                "Mcp-Method": "tools/call",
                "Mcp-Name": "get_context",
                "MCP-Protocol-Version": "2026-07-28",
            },
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "_meta": {
                        "io.modelcontextprotocol/protocolVersion": "2026-07-28",
                        "io.modelcontextprotocol/clientCapabilities": {},
                    },
                    "name": "get_context",
                    "arguments": {"project_id": p, "query": "staging", "max_tokens": 2048},
                },
            },
        )
        assert result.status_code == 200, result.text
        body = result.json()["result"]
        assert not body.get("isError"), body
        return body["structuredContent"]

    with ThreadPoolExecutor(2) as pool:
        packs = list(pool.map(call, tokens))
    assert packs[0] == packs[1]
    assert packs[0]["passages"][0]["concept_id"] == "concepts/launch"
    assert packs[0]["token_count"] <= 2048


@pytest.mark.parametrize("mode", ["private_redirect", "large_response", "compressed"])
async def test_url_redirect_and_transfer_limits(monkeypatch, mode):
    import mace.fetch as fetch

    requests = []

    class Body:
        async def iter_chunked(self, size):
            yield b"0123456789"

    class Response:
        status = 302 if mode == "private_redirect" else 200
        headers = (
            {"Location": "http://127.0.0.1/private"}
            if mode == "private_redirect"
            else {"Content-Encoding": "gzip" if mode == "compressed" else "identity"}
        )
        content = Body()
        url = "https://public.example/source"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

    class Session:
        def __init__(self, **kwargs):
            assert kwargs["trust_env"] is False
            assert kwargs["auto_decompress"] is False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        def get(self, url, allow_redirects):
            assert allow_redirects is False
            requests.append(url)
            return Response()

    monkeypatch.setattr(fetch.aiohttp, "TCPConnector", lambda **kwargs: None)
    monkeypatch.setattr(fetch.aiohttp, "ClientSession", Session)
    monkeypatch.setattr(fetch, "MAX_INPUT", 8)
    with pytest.raises(MaceError) as error:
        await fetch.fetch_url("https://public.example/source")
    assert (
        error.value.code
        == {
            "private_redirect": "FORBIDDEN",
            "large_response": "LIMIT_EXCEEDED",
            "compressed": "UNSUPPORTED_FORMAT",
        }[mode]
    )
    assert requests == ["https://public.example/source"]
