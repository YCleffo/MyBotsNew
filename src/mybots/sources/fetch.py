"""Explicit, code-registered fetch backend contract."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from mybots.storage.http import HttpResponse, SafeHttpClient


def _empty_headers() -> dict[str, str]:
    return {}


def _empty_metadata() -> dict[str, Any]:
    return {}


@dataclass(frozen=True, slots=True)
class FetchSpec:
    backend_key: str
    locator: str
    variant_key: str
    headers: dict[str, str] = field(default_factory=_empty_headers)
    expires_at: datetime | None = None
    metadata: dict[str, Any] = field(default_factory=_empty_metadata)


class FetchBackend(Protocol):
    key: str

    async def fetch(self, spec: FetchSpec) -> HttpResponse: ...


class FetchBackendRegistry:
    def __init__(self) -> None:
        self._backends: dict[str, FetchBackend] = {}
        self._frozen = False

    def register(self, backend: FetchBackend) -> None:
        if self._frozen or backend.key in self._backends:
            raise ValueError(f"cannot register fetch backend {backend.key!r}")
        self._backends[backend.key] = backend

    def freeze(self) -> None:
        self._frozen = True

    def require(self, key: str) -> FetchBackend:
        if key not in self._backends:
            raise KeyError(key)
        return self._backends[key]

    @property
    def registered_keys(self) -> frozenset[str]:
        return frozenset(self._backends)


class SafeHttpFetchBackend:
    key = "safe_http"

    def __init__(self, client: SafeHttpClient) -> None:
        self.client = client

    async def fetch(self, spec: FetchSpec) -> HttpResponse:
        return await self.client.fetch(spec.locator)
