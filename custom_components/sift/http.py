"""HTTP session helpers: TLS context and static hostname resolution."""

from __future__ import annotations

import ipaddress
import socket
import ssl
from pathlib import Path
from urllib.parse import urlparse

import aiohttp
from aiohttp.abc import AbstractResolver, ResolveResult
from aiohttp.resolver import ThreadedResolver


class StaticHostResolver(AbstractResolver):
    """Resolve one hostname to a fixed IP while preserving the original hostname.

    aiohttp uses ``hostname`` for TLS SNI and the HTTP Host header, and ``host``
    for the TCP connection. Returning the original hostname plus the override IP
    keeps certificate verification aligned with the request URL.
    """

    def __init__(self, hostname: str, ip: str) -> None:
        """Map ``hostname`` to ``ip`` and fall back to system DNS otherwise."""
        self._hostname = hostname.rstrip(".").lower()
        self._ip = ip
        self._family = (
            socket.AF_INET6
            if ipaddress.ip_address(ip).version == 6
            else socket.AF_INET
        )
        self._fallback = ThreadedResolver()

    async def resolve(
        self,
        host: str,
        port: int = 0,
        family: socket.AddressFamily = socket.AF_INET,
    ) -> list[ResolveResult]:
        """Return the override IP for the configured hostname."""
        if host.rstrip(".").lower() == self._hostname:
            return [
                {
                    "hostname": host,
                    "host": self._ip,
                    "port": port,
                    "family": self._family,
                    "proto": socket.IPPROTO_TCP,
                    "flags": socket.AI_NUMERICHOST,
                }
            ]
        return await self._fallback.resolve(host, port, family)

    async def close(self) -> None:
        """Close the fallback resolver."""
        await self._fallback.close()


def hostname_from_uri(api_uri: str) -> str | None:
    """Return the hostname from an ingest URI, if present."""
    return urlparse(api_uri).hostname


def build_ssl_option(
    *,
    verify_ssl: bool,
    tls_ca_file: str | None,
) -> bool | ssl.SSLContext:
    """Build the aiohttp ``ssl`` connector option.

    ``verify_ssl=False`` disables certificate verification. A ``tls_ca_file``
    loads a custom CA bundle while still verifying the URL hostname.
    """
    if not verify_ssl:
        return False
    if tls_ca_file:
        path = Path(tls_ca_file)
        if not path.is_file():
            raise FileNotFoundError(f"tls_ca_file not found: {tls_ca_file}")
        return ssl.create_default_context(cafile=str(path))
    return True


def create_client_session(
    *,
    api_uri: str,
    verify_ssl: bool = True,
    tls_ca_file: str | None = None,
    resolve_ip: str | None = None,
    timeout: aiohttp.ClientTimeout | None = None,
) -> aiohttp.ClientSession:
    """Create an isolated ClientSession for one Sift target."""
    ssl_option = build_ssl_option(verify_ssl=verify_ssl, tls_ca_file=tls_ca_file)
    resolver: AbstractResolver | None = None
    if resolve_ip:
        hostname = hostname_from_uri(api_uri)
        if not hostname:
            raise ValueError("resolve_ip requires api_uri to include a hostname")
        resolver = StaticHostResolver(hostname, resolve_ip)
    connector = aiohttp.TCPConnector(ssl=ssl_option, resolver=resolver)
    return aiohttp.ClientSession(
        timeout=timeout or aiohttp.ClientTimeout(total=30),
        connector=connector,
    )
