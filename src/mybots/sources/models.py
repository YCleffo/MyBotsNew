"""Source domain models and enumerations."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID


@dataclass(frozen=True, slots=True)
class Source:
    """A registered media source (one row from ``sources.sources``)."""

    id: UUID
    key: str
    title: str
    adapter_key: str
    enabled: bool
    sort_order: int
    capabilities: dict[str, Any]
    public_config: dict[str, Any]
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class NormalizedSource:
    """Result of normalizing a URL through a source adapter.

    Produced without network access; the adapter parses the URL only.
    """

    normalized_url: str
    canonical_url: str | None = None
    external_id: str | None = None
    adapter_key: str = ""


def _empty_dict() -> dict[str, Any]:
    return {}


@dataclass(frozen=True, slots=True)
class SourceMetadata:
    """Media metadata probed from a source (requires network)."""

    title: str | None = None
    description: str | None = None
    author_name: str | None = None
    duration_ms: int | None = None
    thumbnail_url: str | None = None
    extra: dict[str, Any] = field(default_factory=_empty_dict)


@dataclass(frozen=True, slots=True)
class DownloadContext:
    """Input context passed to ``SourceAdapter.download``.

    Contains only primitive, JSON-serializable values.
    No DB sessions, no aiogram objects.
    """

    request_item_id: UUID
    original_url: str
    normalized_url: str
    action: str


@dataclass(frozen=True, slots=True)
class DownloadResult:
    """Minimal result returned by an adapter download call.

    Phase 6 will fill in media storage details.
    """

    success: bool
    storage_key: str | None = None
    error_code: str | None = None
    error_message: str | None = None
