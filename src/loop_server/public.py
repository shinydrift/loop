"""Requests to addresses that come from Slack or from other servers, and not from the settings.

They reach only public addresses. Else someone could have loop read what only its own network can
reach, such as the database or a cloud's page of secrets. The address is checked at the moment of
connecting, so a name that leads elsewhere by then does not help.
"""

import asyncio
import socket
from collections.abc import Collection
from ipaddress import ip_address, ip_network
from typing import Any
from urllib.parse import urlsplit

import httpcore2
import httpx2

SECONDS = 20
# Stands for an IPv4 address, which could be a private one.
NAT64 = ip_network("64:ff9b::/96")


def is_public(address: str) -> bool:
    ip = ip_address(address.partition("%")[0])
    is_nat64 = ip.version == 6 and ip in NAT64
    return ip.is_global and not ip.is_multicast and not is_nat64


def is_allowed(url: str, internal: Collection[str]) -> bool:
    """Whether to go there at all: encrypted, unless the settings name the host."""
    try:
        parts = urlsplit(url)
        host = parts.hostname
        _ = parts.port  # Raises for one that is no number.
    except ValueError:
        return False
    if not host or parts.username or parts.password:
        return False
    return parts.scheme == "https" or (parts.scheme == "http" and host in internal)


class _Checked(httpcore2.AsyncNetworkBackend):
    def __init__(self, internal: Collection[str]) -> None:
        self.internal = internal
        self.inner = httpcore2.AnyIOBackend()

    async def connect_tcp(self, host: str, port: int, timeout=None, **options: Any):
        if host in self.internal:
            return await self.inner.connect_tcp(host, port, timeout=timeout, **options)
        try:
            async with asyncio.timeout(timeout):
                found = await asyncio.get_running_loop().getaddrinfo(
                    host, port, type=socket.SOCK_STREAM
                )
        except TimeoutError:
            raise httpcore2.ConnectTimeout(f"no address for {host} in time") from None
        except OSError:
            raise httpcore2.ConnectError(f"there is no server {host}") from None
        addresses = list(dict.fromkeys(entry[4][0] for entry in found))
        if not all(map(is_public, addresses)):
            raise httpcore2.ConnectError(f"{host} is not a public address")
        # The certificate is still checked against the name.
        for address in addresses[:-1]:
            try:
                return await self.inner.connect_tcp(address, port, timeout=timeout, **options)
            except (httpcore2.ConnectError, httpcore2.ConnectTimeout):
                continue
        return await self.inner.connect_tcp(addresses[-1], port, timeout=timeout, **options)

    async def connect_unix_socket(self, path: str, timeout=None, **options: Any):
        raise httpcore2.ConnectError("not a public address")

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


class _Transport(httpx2.AsyncHTTPTransport):
    def __init__(self, internal: Collection[str]) -> None:
        super().__init__()
        self._pool = httpcore2.AsyncConnectionPool(
            ssl_context=httpx2.create_ssl_context(), network_backend=_Checked(internal)
        )


def open_client(internal: Collection[str], **options: Any) -> httpx2.AsyncClient:
    """Follows no redirects, as what is sent is meant for the address that a person approved."""
    options = {"timeout": SECONDS, **options, "follow_redirects": False}
    return httpx2.AsyncClient(transport=_Transport(internal), trust_env=False, **options)
