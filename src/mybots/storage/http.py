"""SSRF-resistant bounded HTTP streaming primitives."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
import ssl
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Iterable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Protocol
from urllib.parse import urljoin, urlsplit

import httpcore
import httpx
from httpcore._backends.anyio import AnyIOBackend


class SafeHttpError(RuntimeError):
    pass


class UnsafeDestinationError(SafeHttpError):
    pass


class DnsResolutionError(SafeHttpError):
    pass


class RedirectLimitError(SafeHttpError):
    pass


class NetworkTransportError(SafeHttpError):
    pass


class RemoteAssetTooLargeError(SafeHttpError):
    pass


def parse_retry_after(value: str | None) -> float | None:
    """Parse delay-seconds or HTTP-date, retaining no raw response metadata."""
    if not value:
        return None
    value = value.strip()
    if not value or len(value) > 128:
        return None
    if value.isascii() and value.isdecimal():
        seconds = float(value)
    else:
        try:
            until = parsedate_to_datetime(value)
            if until.tzinfo is None:
                until = until.replace(tzinfo=UTC)
            seconds = (until - datetime.now(UTC)).total_seconds()
        except (TypeError, ValueError, OverflowError):
            return None
    # Never let a malformed upstream delay overflow the job scheduler.
    return min(max(0.0, seconds), 7 * 86400.0)


class RemoteHttpStatusError(SafeHttpError):
    def __init__(self, status_code: int, *, retry_after_seconds: float | None = None) -> None:
        super().__init__(f"HTTP status {status_code}")
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds


class AddressResolver(Protocol):
    def resolve(self, hostname: str, port: int) -> list[str]: ...


class SystemAddressResolver:
    def resolve(self, hostname: str, port: int) -> list[str]:
        try:
            infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise DnsResolutionError("DNS resolution failed") from exc
        return list(dict.fromkeys(str(info[4][0]) for info in infos))


def _approved_addresses(addresses: list[str]) -> list[str]:
    if not addresses:
        raise DnsResolutionError("DNS returned no addresses")
    for value in addresses:
        try:
            address = ipaddress.ip_address(value)
        except ValueError as exc:
            raise DnsResolutionError("DNS returned an invalid address") from exc
        if not address.is_global:
            raise UnsafeDestinationError("destination resolves to a blocked network")
    return addresses


def validate_url(url: str, resolver: AddressResolver | None = None) -> None:
    parts = urlsplit(url)
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username
        or parts.password
    ):
        raise UnsafeDestinationError("only credential-free http/https URLs are allowed")
    _approved_addresses(
        (resolver or SystemAddressResolver()).resolve(
            parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)
        )
    )


class PinnedNetworkBackend(httpcore.AsyncNetworkBackend):
    """httpcore opens a numeric approved address while retaining the original TLS host."""

    def __init__(self, resolver: AddressResolver) -> None:
        self.resolver = resolver
        self._network = AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        addresses = _approved_addresses(await asyncio.to_thread(self.resolver.resolve, host, port))
        return await self._network.connect_tcp(
            addresses[0],
            port,
            timeout=timeout,
            local_address=local_address,
            socket_options=socket_options,
        )

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        raise UnsafeDestinationError("Unix sockets are not allowed")

    async def sleep(self, seconds: float) -> None:
        await self._network.sleep(seconds)


class PinnedAsyncHTTPTransport(httpx.AsyncHTTPTransport):
    def __init__(self, resolver: AddressResolver) -> None:
        super().__init__(trust_env=False)
        self._pool = httpcore.AsyncConnectionPool(
            network_backend=PinnedNetworkBackend(resolver),
        )


@dataclass(slots=True)
class StreamResponse:
    url: str
    status_code: int
    content_type: str | None
    content_length: int | None
    chunks: AsyncIterator[bytes]


class SafeHttpClient:
    def __init__(
        self,
        *,
        max_bytes: int = 100 * 1024 * 1024,
        connect_timeout: float = 10,
        read_timeout: float = 60,
        max_redirects: int = 5,
        resolver: AddressResolver | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.max_bytes = max_bytes
        self.timeout = httpx.Timeout(read_timeout, connect=connect_timeout)
        self.max_redirects = max_redirects
        self.resolver = resolver or SystemAddressResolver()
        self.transport = transport

    @asynccontextmanager
    async def fetch_stream(
        self,
        url: str,
        *,
        max_bytes: int | None = None,
        validate_destination: Callable[[str], None] | None = None,
        headers: dict[str, str] | None = None,
    ) -> AsyncGenerator[StreamResponse, None]:
        limit = max_bytes or self.max_bytes
        current = url
        request_headers: dict[str, str] = {}
        if headers:
            for header_name, header_value in headers.items():
                request_headers[header_name] = header_value
        try:
            async with httpx.AsyncClient(
                timeout=self.timeout,
                follow_redirects=False,
                trust_env=False,
                transport=self.transport or PinnedAsyncHTTPTransport(self.resolver),
            ) as client:
                for _ in range(self.max_redirects + 1):
                    if validate_destination is not None:
                        validate_destination(current)
                    validate_url(current, self.resolver)
                    async with client.stream("GET", current, headers=request_headers) as response:
                        if response.is_redirect:
                            location = response.headers.get("location")
                            if not location:
                                raise RedirectLimitError("redirect without location")
                            next_url = urljoin(current, location)
                            if urlsplit(next_url).hostname != urlsplit(current).hostname:
                                filtered_headers: dict[str, str] = {}
                                for header_name, header_value in request_headers.items():
                                    if header_name.lower() not in {"authorization", "cookie"}:
                                        filtered_headers[header_name] = header_value
                                request_headers = filtered_headers
                            current = next_url
                            continue
                        if response.status_code >= 400:
                            raise RemoteHttpStatusError(
                                response.status_code,
                                retry_after_seconds=parse_retry_after(
                                    response.headers.get("retry-after")
                                ),
                            )
                        length = response.headers.get("content-length")
                        content_length = int(length) if length and length.isdigit() else None
                        if content_length is not None and content_length > limit:
                            raise RemoteAssetTooLargeError("response exceeds configured size limit")
                        received = 0

                        async def bounded() -> AsyncIterator[bytes]:
                            nonlocal received
                            async for chunk in response.aiter_bytes(64 * 1024):
                                received += len(chunk)
                                if received > limit:
                                    raise RemoteAssetTooLargeError(
                                        "response exceeds configured size limit"
                                    )
                                yield chunk

                        yield StreamResponse(
                            str(response.url),
                            response.status_code,
                            response.headers.get("content-type", "").split(";", 1)[0].lower()
                            or None,
                            content_length,
                            bounded(),
                        )
                        return
        except (httpx.TransportError, ssl.SSLError) as exc:
            raise NetworkTransportError("remote transport failed") from exc
        raise RedirectLimitError("redirect limit exceeded")

    async def fetch_limited_bytes(
        self, url: str, *, max_bytes: int, headers: dict[str, str] | None = None
    ) -> tuple[str, str | None, bytes]:
        async with self.fetch_stream(url, max_bytes=max_bytes, headers=headers) as response:
            chunks = [chunk async for chunk in response.chunks]
            return response.url, response.content_type, b"".join(chunks)
