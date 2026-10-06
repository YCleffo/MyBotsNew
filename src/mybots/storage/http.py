"""SSRF-resistant bounded HTTP streaming primitives."""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import httpx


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


class RemoteHttpStatusError(SafeHttpError):
    def __init__(self, status_code: int) -> None:
        super().__init__(f"HTTP status {status_code}")
        self.status_code = status_code


def validate_url(url: str) -> None:
    parts = urlsplit(url)
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username
        or parts.password
    ):
        raise UnsafeDestinationError("only credential-free http/https URLs are allowed")
    try:
        infos = socket.getaddrinfo(parts.hostname, None, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise DnsResolutionError("DNS resolution failed") from exc
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if any(
            (
                address.is_private,
                address.is_loopback,
                address.is_link_local,
                address.is_reserved,
                address.is_multicast,
                address.is_unspecified,
            )
        ):
            raise UnsafeDestinationError("destination resolves to a blocked network")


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
    ) -> None:
        self.max_bytes = max_bytes
        self.timeout = httpx.Timeout(read_timeout, connect=connect_timeout)
        self.max_redirects = max_redirects

    @asynccontextmanager
    async def fetch_stream(
        self, url: str, *, max_bytes: int | None = None
    ) -> AsyncGenerator[StreamResponse, None]:
        limit = max_bytes or self.max_bytes
        current = url
        try:
            async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=False) as client:
                for _ in range(self.max_redirects + 1):
                    validate_url(current)
                    async with client.stream("GET", current) as response:
                        if response.is_redirect:
                            location = response.headers.get("location")
                            if not location:
                                raise RedirectLimitError("redirect without location")
                            current = urljoin(current, location)
                            continue
                        if response.status_code >= 400:
                            raise RemoteHttpStatusError(response.status_code)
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
        except httpx.TransportError as exc:
            raise NetworkTransportError("remote transport failed") from exc
        raise RedirectLimitError("redirect limit exceeded")

    async def fetch_limited_bytes(
        self, url: str, *, max_bytes: int
    ) -> tuple[str, str | None, bytes]:
        async with self.fetch_stream(url, max_bytes=max_bytes) as response:
            chunks = [chunk async for chunk in response.chunks]
            return response.url, response.content_type, b"".join(chunks)
