"""Transport-neutral result presentation model and builder.

ResultPresentation is the single source of truth for how a completed download
should be shown to the user. It is built from domain objects (MediaItem,
MediaAsset, DownloadRequest) and consumed by transport-specific renderers
(Telegram, HTTP API, future Vue frontend).
"""

from __future__ import annotations

import html
from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

from mybots.core.text import normalize_for_caption
from mybots.core.types import JSONObject

_TELEGRAM_CAPTION_LIMIT = 1024


@dataclass(frozen=True, slots=True)
class ResultAction:
    """An inline action the user can trigger on a result card."""

    key: str  # e.g. "description", "audio"
    label: str  # Display text: "Описание", "Аудио"
    enabled: bool = True


@dataclass(frozen=True, slots=True)
class ResultAsset:
    """A single deliverable asset within the result."""

    asset_id: UUID
    media_kind: str  # video / audio / image / document / animation
    asset_role: str  # original / audio / thumbnail / cover
    mime_type: str | None
    size_bytes: int | None
    duration_ms: int | None
    filename: str
    position: int
    has_audio: bool | None = None

    @property
    def supports_audio(self) -> bool:
        return (
            self.media_kind == "video"
            and self.asset_role in {"original", "remuxed"}
            and self.has_audio is not False
        )


def _default_metadata() -> JSONObject:
    return {}


def source_label_fallback(source_key: str, title: str | None = None) -> str:
    """Derive a human-readable display label without relying on a closed static map."""
    if title and title.strip():
        return title.strip()
    return source_key.replace("_", " ").title()


def source_caption(url: str, label: str) -> str:
    """Render the public source, keeping the URL and label separate from user HTML."""
    return f'Источник: <a href="{html.escape(url)}">{html.escape(label)}</a>'


@dataclass(frozen=True, slots=True)
class ResultPresentation:
    """Transport-neutral presentation of a completed download result."""

    request_id: UUID
    source: str  # machine key, e.g. "youtube"
    source_label: str  # display label, e.g. "YouTube"
    original_url: str  # the URL the user originally sent
    canonical_url: str | None  # deduplication canonical form
    content_kind: str  # "single" or "collection"
    collection_kind: str | None  # "playlist", "gallery", "carousel", etc.
    title: str | None
    description: str | None  # full raw description from source
    author: str | None
    published_at: datetime | None
    assets: tuple[ResultAsset, ...]
    available_actions: tuple[ResultAction, ...]
    metadata: JSONObject = field(default_factory=_default_metadata)

    def build_caption(
        self,
        *,
        source_url_for_link: str | None = None,
        max_caption_length: int = _TELEGRAM_CAPTION_LIMIT,
    ) -> tuple[str, bool]:
        """Build a clean plain caption string for this result."""
        clean_title, clean_description = normalize_for_caption(self.title, self.description)

        source_line = f"Источник: {self.source_label}"
        parts: list[str] = [source_line]
        if clean_title:
            parts.append(clean_title)

        full = " ".join(p for p in parts if p)
        description_truncated = False

        if clean_description:
            candidate = f"{full} {clean_description}"
            if len(candidate) <= max_caption_length:
                full = candidate
            else:
                description_truncated = True

        if len(full) > max_caption_length:
            full = full[: max_caption_length - 1].rstrip() + "…"
            description_truncated = True

        return full, description_truncated

    def build_telegram_html_caption(
        self,
        *,
        source_url_for_link: str | None = None,
        max_caption_length: int = _TELEGRAM_CAPTION_LIMIT,
    ) -> tuple[str, bool]:
        """Build a formatted Telegram HTML caption with a clickable source link."""
        link_url = source_url_for_link or self.original_url
        prefix = "Источник: "
        label_limit = max_caption_length - len(prefix)
        if label_limit < 1:
            raise ValueError("Caption limit leaves no room for the source link")
        label = self.source_label[:label_limit]
        visible_length = len(prefix) + len(label)
        clean_title, clean_description = normalize_for_caption(self.title, self.description)
        parts = [source_caption(link_url, label)]
        remaining = max_caption_length - visible_length
        if clean_title and len(clean_title) + 1 > remaining:
            if remaining >= 2:
                parts.append(html.escape(clean_title[: remaining - 2].rstrip() + "…"))
            return " ".join(parts), bool(clean_description)
        if clean_title:
            parts.append(html.escape(clean_title))
            remaining -= len(clean_title) + 1
        if clean_description and len(clean_description) + 1 <= remaining:
            parts.append(html.escape(clean_description))
            return " ".join(parts), False
        return " ".join(parts), bool(clean_description)

    @property
    def has_description(self) -> bool:
        return bool(normalize_for_caption(None, self.description)[1])

    @property
    def has_deliverable_audio(self) -> bool:
        """True when a primary video asset has an audio stream."""
        return any(asset.supports_audio for asset in self.assets)


class ResultPresentationBuilder:
    """Builds production ResultPresentation objects from persisted domain data."""

    @staticmethod
    def build(
        *,
        request_id: UUID,
        source_key: str,
        source_title: str | None,
        original_url: str,
        canonical_url: str | None = None,
        content_kind: str = "single",
        collection_kind: str | None = None,
        title: str | None = None,
        description: str | None = None,
        author: str | None = None,
        published_at: datetime | None = None,
        assets: list[ResultAsset] | None = None,
        metadata: JSONObject | None = None,
    ) -> ResultPresentation:
        asset_tuple = tuple(assets or [])
        display_label = source_label_fallback(source_key, source_title)

        has_audio = any(asset.supports_audio for asset in asset_tuple)
        has_desc = bool(normalize_for_caption(None, description)[1])

        actions: list[ResultAction] = []
        if has_desc:
            actions.append(ResultAction("description", "Описание"))
        if has_audio:
            actions.append(ResultAction("audio", "Аудио"))

        return ResultPresentation(
            request_id=request_id,
            source=source_key,
            source_label=display_label,
            original_url=original_url,
            canonical_url=canonical_url,
            content_kind=content_kind,
            collection_kind=collection_kind,
            title=title,
            description=description,
            author=author,
            published_at=published_at,
            assets=asset_tuple,
            available_actions=tuple(actions),
            metadata=metadata or {},
        )
