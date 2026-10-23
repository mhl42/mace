import asyncio
import ipaddress
import socket
from urllib.parse import urljoin, urlsplit

import aiohttp
from aiohttp.abc import AbstractResolver

from .errors import MaceError
from .limits import FETCH_SECONDS, MAX_INPUT, REDIRECTS


def public_ip(address):
    ip = ipaddress.ip_address(address.split("%")[0])
    if not ip.is_global or ip.is_multicast or getattr(ip, "ipv4_mapped", None):
        raise MaceError("FORBIDDEN", "URLs must resolve only to public internet addresses.", 403)


def validate_url(url):
    try:
        p = urlsplit(url)
        if (
            p.scheme not in ("http", "https")
            or not p.hostname
            or p.username
            or p.password
            or "%" in p.hostname
            or len(url) > 4096
            or p.port not in (None, 80, 443)
        ):
            raise ValueError()
        try:
            ipaddress.ip_address(p.hostname)
        except ValueError:
            if p.hostname.lower() == "localhost" or p.hostname.lower().endswith((".localhost", ".local")):
                raise MaceError("FORBIDDEN", "Local destinations are blocked.", 403) from None
        else:
            public_ip(p.hostname)
    except ValueError:
        raise MaceError(
            "VALIDATION_ERROR", "Use a public HTTP(S) URL on port 80 or 443, without credentials."
        ) from None
    return p


class PublicResolver(AbstractResolver):
    async def resolve(self, host, port=0, family=socket.AF_INET):
        answers = await asyncio.get_running_loop().getaddrinfo(
            host, port, type=socket.SOCK_STREAM, family=socket.AF_UNSPEC
        )
        result = []
        for af, _, proto, _, addr in answers:
            public_ip(addr[0])
            result.append(
                {
                    "hostname": host,
                    "host": addr[0],
                    "port": port,
                    "family": af,
                    "proto": proto,
                    "flags": socket.AI_NUMERICHOST,
                }
            )
        return result

    async def close(self):
        pass


async def fetch_url(url):
    # The connector uses these exact validated addresses. No second DNS lookup or proxy.
    connector = aiohttp.TCPConnector(resolver=PublicResolver(), use_dns_cache=False)
    try:
        async with (
            asyncio.timeout(FETCH_SECONDS),
            aiohttp.ClientSession(
                connector=connector,
                trust_env=False,
                auto_decompress=False,
                headers={"User-Agent": "MACE/0.1 (local knowledge capture)", "Accept-Encoding": "identity"},
            ) as session,
        ):
            for redirects in range(REDIRECTS + 1):
                validate_url(url)
                async with session.get(url, allow_redirects=False) as response:
                    if response.status in (301, 302, 303, 307, 308):
                        if redirects == REDIRECTS or not response.headers.get("Location"):
                            raise MaceError(
                                "LIMIT_EXCEEDED", "Redirect limit exceeded or redirect has no destination."
                            )
                        url = urljoin(url, response.headers["Location"])
                        continue
                    if response.status != 200:
                        raise MaceError(
                            "FETCH_FAILED",
                            f"Public URL returned HTTP {response.status}. Login-only pages are unsupported.",
                        )
                    if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                        raise MaceError(
                            "UNSUPPORTED_FORMAT",
                            "Server ignored the uncompressed transfer request. Download the document and upload it locally.",
                        )
                    data = bytearray()
                    async for chunk in response.content.iter_chunked(65536):
                        data.extend(chunk)
                        if len(data) > MAX_INPUT:
                            raise MaceError(
                                "LIMIT_EXCEEDED", f"Downloaded content exceeds {MAX_INPUT // 1024**2} MiB."
                            )
                    return (
                        bytes(data),
                        str(response.url),
                        response.headers.get("Content-Type", "").split(";")[0],
                    )
    except (aiohttp.ClientError, TimeoutError, OSError):
        raise MaceError(
            "FETCH_FAILED",
            f"URL could not be fetched within {FETCH_SECONDS} seconds. Check public access and retry.",
        ) from None
