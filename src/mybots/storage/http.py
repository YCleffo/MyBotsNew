"""SSRF-resistant streaming HTTP client for media sources."""

from __future__ import annotations

import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import httpx


class SafeHttpError(RuntimeError):
    pass


class RemoteAssetTooLargeError(SafeHttpError):
    pass


@dataclass(frozen=True, slots=True)
class HttpResponse:
    url: str
    status_code: int
    content_type: str | None
    body: bytes


def _public_ips(hostname: str) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    try:
        literal = ipaddress.ip_address(hostname)
        return [literal]
    except ValueError:
        try:
            records = socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise SafeHttpError("DNS resolution failed") from exc
        return list({ipaddress.ip_address(row[4][0]) for row in records})


def validate_url(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise SafeHttpError("only http/https URLs are allowed")
    if parts.username or parts.password:
        raise SafeHttpError("URL userinfo is not allowed")
    for address in _public_ips(parts.hostname):
        if (
            address.is_private
            or address.is_loopback
            or address.is_link_local
            or address.is_reserved
            or address.is_multicast
            or address.is_unspecified
        ):
            raise SafeHttpError("destination resolves to a blocked network")


class SafeHttpClient:
    def __init__(
        self,
        *,
        max_bytes: int = 100 * 1024 * 1024,
        connect_timeout: float = 10.0,
        read_timeout: float = 60.0,
        max_redirects: int = 5,
    ) -> None:
        self.max_bytes = max_bytes
        self.timeout = httpx.Timeout(read_timeout, connect=connect_timeout)
        self.max_redirects = max_redirects

    async def fetch(self, url: str, *, accepted_types: set[str] | None = None) -> HttpResponse:
        current = url
        async with httpx.AsyncClient(timeout=self.timeout, follow_redirects=False) as client:
            for _ in range(self.max_redirects + 1):
                validate_url(current)
                response = await client.get(current)
                if response.is_redirect:
                    location = response.headers.get("location")
                    if not location:
                        raise SafeHttpError("redirect without location")
                    current = urljoin(current, location)
                    continue
                if response.status_code >= 400:
                    raise SafeHttpError(f"HTTP status {response.status_code}")
                content_type = (
                    response.headers.get("content-type", "").split(";", 1)[0].lower() or None
                )
                if accepted_types and content_type not in accepted_types:
                    raise SafeHttpError("response content type is not allowed")
                if len(response.content) > self.max_bytes:
                    raise RemoteAssetTooLargeError("response exceeds configured size limit")
                return HttpResponse(
                    str(response.url), response.status_code, content_type, response.content
                )
        raise SafeHttpError("redirect limit exceeded")
