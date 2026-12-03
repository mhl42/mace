import asyncio
import io
import os
import socket
import subprocess
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor

import pytest

from mace import extract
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
def test_kernel_denies_converter_network(child, tmp_path):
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
        code = f"from mace.extract import sandbox_limits; sandbox_limits({str(tmp_path)!r}); " + probe
        p = subprocess.run(
            converter_command([sys.executable, "-c", code], tmp_path),
            capture_output=True,
            text=True,
            cwd=tmp_path,
        )
    assert p.returncode != 0
    assert "PermissionError" in p.stderr, p.stderr


@pytest.mark.parametrize("child", [False, True])
def test_kernel_confines_converter_files(child, tmp_path, monkeypatch):
    work, private = tmp_path / "work", tmp_path / "private"
    work.mkdir()
    private.mkdir()
    (private / "secret.txt").write_text("secret")
    monkeypatch.setattr(extract, "PRIVATE_PATHS", {str(private)})
    probe = f"""
import os
found = []
for label, action in (
    ("READ", lambda: open({str(private / "secret.txt")!r}).read()),
    ("LIST", lambda: os.listdir({str(private)!r})),
    ("WRITE", lambda: open({str(tmp_path / "outside.txt")!r}, "w").write("x")),
    ("WORK", lambda: open({str(work / "inside.txt")!r}, "w").write("x")),
):
    try:
        action()
        found.append(label)
    except OSError:
        pass
print(",".join(found))
"""
    if child:
        probe = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {probe!r}], check=True)"
    code = (
        f"from mace.extract import sandbox_limits\nprint('\\n'.join(sandbox_limits({str(work)!r})))\n" + probe
    )
    p = subprocess.run(
        converter_command([sys.executable, "-c", code], work),
        capture_output=True,
        text=True,
        cwd=work,
        env={**os.environ, extract.PRIVATE_ENV: str(private)},
    )
    assert p.returncode == 0, p.stderr
    if "no Landlock support" in p.stdout:
        pytest.skip("This kernel cannot confine converter files.")
    assert p.stdout.split() == ["WORK"]
    assert not (tmp_path / "outside.txt").exists()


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


def lying_zip(name, actual, declared):
    """A member whose headers declare fewer bytes than its stream inflates to."""
    import struct
    import zlib

    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(name, actual)
    raw = bytearray(b.getvalue())
    crc = zlib.crc32(actual[:declared])
    central = raw.rfind(b"PK\x01\x02")
    struct.pack_into("<I", raw, central + 16, crc)
    struct.pack_into("<I", raw, central + 24, declared)
    struct.pack_into("<I", raw, 14, crc)
    struct.pack_into("<I", raw, 22, declared)
    return bytes(raw)


def test_zip_members_cannot_inflate_past_declared_size(store, monkeypatch):
    from mace import zipsafe

    payload = lying_zip("a.md", b"---\ntype: Concept\n---\n" + b"A" * (8 * 1024 * 1024), 24)
    # The standard reader accepts this archive and inflates all of it before it truncates.
    with zipfile.ZipFile(io.BytesIO(payload)) as z:
        assert len(z.read("a.md")) == 24
    produced = []
    real = zipsafe.zlib.decompressobj

    class Counting:
        def __init__(self, *args):
            self.inner = real(*args)

        def decompress(self, data, limit):
            block = self.inner.decompress(data, limit)
            produced.append(len(block))
            return block

        eof = property(lambda self: self.inner.eof)
        unconsumed_tail = property(lambda self: self.inner.unconsumed_tail)

    monkeypatch.setattr(zipsafe.zlib, "decompressobj", Counting)
    with pytest.raises(MaceError, match="Invalid or unsupported zip"):
        import_project(store, payload)
    assert sum(produced) <= zipsafe.CHUNK
    with pytest.raises(zipfile.BadZipFile):
        extract.check_zip(lying_zip("word/document.xml", b"<w/>" + b" " * 100000, 4))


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
