"""Source domain models and enumerations."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID

from mybots.core.types import JSONObject
from mybots.downloads.quality import VideoQuality

if TYPE_CHECKING:
    from mybots.sources.access.models import AuthProfileRef
    from mybots.sources.fetch import FetchSpec


def _empty_dict() -> JSONObject:
    return {}


def _empty_variants() -> list[MediaVariant]:
    return []


def _empty_items() -> list[ResolvedItem]:
    return []


@dataclass(frozen=True, slots=True)
class Source:
    """A registered media source (one row from ``sources.sources``)."""

    id: UUID
    key: str
    title: str
    adapter_key: str
    enabled: bool
    sort_order: int
    capabilities: JSONObject
    public_config: JSONObject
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


@dataclass(frozen=True, slots=True)
class MediaVariant:
    """A safe source-provided representation of a media asset."""

    format_id: str | None = None
    protocol: str | None = None
    mime: str | None = None
    container: str | None = None
    codec: str | None = None
    width: int | None = None
    height: int | None = None
    duration_ms: int | None = None
    bitrate_bps: int | None = None
    size_bytes: int | None = None
    language: str | None = None
    kind: str = "video"
    asset_role: str = "original"
    fetch_spec: FetchSpec | None = None
    metadata: JSONObject = field(default_factory=_empty_dict)


@dataclass(frozen=True, slots=True)
class ResolvedItem:
    position: int
    external_id: str | None
    media_kind: str
    title: str | None = None
    duration_ms: int | None = None
    thumbnail: str | None = None
    variants: list[MediaVariant] = field(default_factory=_empty_variants)
    metadata: JSONObject = field(default_factory=_empty_dict)


@dataclass(frozen=True, slots=True)
class ResolvedContent:
    source: str
    canonical_url: str
    external_id: str | None
    content_type: str
    title: str | None = None
    description: str | None = None
    author: str | None = None
    published_at: datetime | None = None
    metadata: JSONObject = field(default_factory=_empty_dict)
    items: list[ResolvedItem] = field(default_factory=_empty_items)
    collection_kind: str = "gallery"
    max_total_bytes: int | None = None
    auth_profile: AuthProfileRef | None = None

    def __post_init__(self) -> None:
        if self.content_type not in {"single", "collection"}:
            raise ValueError("content_type must be 'single' or 'collection'")
        if not self.items:
            raise ValueError("resolved content must contain at least one item")
        positions = [item.position for item in self.items]
        if positions != list(range(1, len(positions) + 1)):
            raise ValueError("resolved item positions must be contiguous and ordered")


@dataclass(frozen=True, slots=True)
class SourceMetadata:
    """Media metadata probed from a source (requires network)."""

    title: str | None = None
    description: str | None = None
    author_name: str | None = None
    duration_ms: int | None = None
    thumbnail_url: str | None = None
    extra: JSONObject = field(default_factory=_empty_dict)


@dataclass(frozen=True, slots=True)
class DownloadContext:
    """Input context passed to ``SourceAdapter.resolve``.

    Contains only primitive values.
    No DB sessions, no external transport objects.
    """

    request_item_id: UUID
    original_url: str
    normalized_url: str
    action: str
    preferred_auth_profile_id: str | None = None
    allow_operator_auth: bool = False
    as_document: bool = False
    video_quality: VideoQuality = VideoQuality.MEDIUM


@dataclass(frozen=True, slots=True)
class DownloadResult:
    """Minimal result returned by an adapter download call."""

    success: bool
    storage_key: str | None = None
    error_code: str | None = None
    error_message: str | None = None
