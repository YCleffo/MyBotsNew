"""Explicit, code-registered fetch backend contract."""

from __future__ import annotations

from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Protocol

from mybots.core.types import JSONObject
from mybots.downloads.quality import VideoQuality
from mybots.sources.access.models import AuthProfileRef
from mybots.sources.instagram.urls import validate_unscoped_destination
from mybots.storage.http import SafeHttpClient, StreamResponse


def _empty_headers() -> dict[str, str]:
    return {}


def _empty_metadata() -> JSONObject:
    return {}


@dataclass(frozen=True, slots=True)
class FetchSpec:
    backend_key: str
    locator: str
    variant_key: str
    headers: dict[str, str] = field(default_factory=_empty_headers)
    expires_at: datetime | None = None
    metadata: JSONObject = field(default_factory=_empty_metadata)
    max_bytes: int | None = None
    auth_profile: AuthProfileRef | None = None
    source_key: str | None = None

    def with_video_quality(self, kind: str, quality: VideoQuality) -> FetchSpec:
        if kind != "video":
            return self
        return replace(
            self,
            variant_key=quality.variant(self.variant_key),
            metadata={**self.metadata, "video_quality": quality.value},
        )

    @property
    def video_quality(self) -> VideoQuality:
        return VideoQuality.stored(self.metadata.get("video_quality"))


class FetchBackend(Protocol):
    key: str

    def stream(self, spec: FetchSpec) -> AbstractAsyncContextManager[StreamResponse]: ...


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

    def stream(self, spec: FetchSpec) -> AbstractAsyncContextManager[StreamResponse]:
        return self.client.fetch_stream(
            spec.locator,
            max_bytes=spec.max_bytes,
            validate_destination=validate_unscoped_destination,
        )
