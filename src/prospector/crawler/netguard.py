"""Refuse to connect to private, loopback, link-local or otherwise non-public addresses.

A search result, a redirect or a link can point anywhere, including at this machine or the
local network. The check sits at the moment of connecting: the host name is resolved here,
every address is checked, and the connection goes to the address that was checked. So it
covers redirects and robots.txt, and a DNS answer cannot change in between.

Tests need servers on this machine. ``PROSPECTOR_TEST_HOSTS`` ("site.com=127.0.0.1:8080,...")
maps the listed names to a local server, and is ignored unless ``PROSPECTOR_ENV=test``.
Every other name stays guarded.
"""

from __future__ import annotations

import asyncio
import ipaddress
import os
import socket
from collections.abc import Iterable

import httpcore
import httpx

TEST_HOSTS_ENV = "PROSPECTOR_TEST_HOSTS"
ENVIRONMENT_ENV = "PROSPECTOR_ENV"
MAX_ADDRESSES = 3
_NAT64 = ipaddress.ip_network("64:ff9b::/96")


class PrivateAddressError(Exception):
    """The host resolves to an address that is not on the public internet."""

    def __init__(self, host: str, address: str) -> None:
        super().__init__(f"{host} resolves to the non-public address {address}")
        self.host = host
        self.address = address


def is_public_address(value: str) -> bool:
    try:
        ip = ipaddress.ip_address(value.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):  # IPv4 addresses wrapped in IPv6
        inner = ip.ipv4_mapped or ip.sixtofour or (ip.teredo[1] if ip.teredo else None)
        if inner is None and ip in _NAT64:
            inner = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if inner is not None:
            return is_public_address(str(inner))
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


def test_hosts() -> dict[str, tuple[str, int]]:
    """Fake sites for tests; always empty outside ``PROSPECTOR_ENV=test``."""
    if os.environ.get(ENVIRONMENT_ENV) != "test":
        return {}
    out = {}
    for entry in filter(None, os.environ.get(TEST_HOSTS_ENV, "").split(",")):
        host, _, target = entry.strip().partition("=")
        address, _, port = target.rpartition(":")
        out[host.lower()] = (address, int(port))
    return out


test_hosts.__test__ = False  # type: ignore[attr-defined]  # not a pytest test


async def resolve_public(host: str, port: int) -> list[str]:
    """Addresses of ``host``; raises PrivateAddressError if any of them is not public."""
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError) as exc:
        raise httpcore.ConnectError(f"cannot resolve {host}: {exc}") from None
    addresses = list(dict.fromkeys(info[4][0] for info in infos))
    for address in addresses:
        if not is_public_address(address):
            raise PrivateAddressError(host, address)
    # IPv4 first: many home and Docker networks have no working IPv6
    return sorted(addresses, key=lambda a: ":" in a)


class GuardedBackend(httpcore.AsyncNetworkBackend):
    def __init__(self, inner: httpcore.AsyncNetworkBackend | None = None) -> None:
        self._inner = inner or httpcore.AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable | None = None,
    ) -> httpcore.AsyncNetworkStream:
        fake = test_hosts().get(host.lower())
        if fake is not None:
            if port == 443:  # the fake sites only speak plain HTTP
                raise httpcore.ConnectError(f"{host}: no HTTPS on the test server")
            return await self._inner.connect_tcp(fake[0], fake[1], timeout, local_address)
        error: Exception | None = None
        for address in (await resolve_public(host, port))[:MAX_ADDRESSES]:
            try:
                return await self._inner.connect_tcp(
                    address, port, timeout, local_address, socket_options
                )
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                error = exc
        raise error or httpcore.ConnectError(f"{host} has no address")

    async def connect_unix_socket(self, *args, **kwargs) -> httpcore.AsyncNetworkStream:
        raise PrivateAddressError("unix socket", "local")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


def guarded_transport() -> httpx.AsyncHTTPTransport:
    """httpx transport whose every connection goes through :class:`GuardedBackend`."""
    transport = httpx.AsyncHTTPTransport()
    transport._pool = httpcore.AsyncConnectionPool(
        ssl_context=httpx.create_ssl_context(),
        max_connections=10,
        max_keepalive_connections=5,
        keepalive_expiry=30,
        network_backend=GuardedBackend(),
    )
    return transport


async def is_public_url(url: str) -> bool:
    """For the browser, which makes its own connections."""
    parts = httpx.URL(url)
    try:
        await resolve_public(parts.host, parts.port or 443)
    except (PrivateAddressError, httpcore.ConnectError):
        return False
    return True
