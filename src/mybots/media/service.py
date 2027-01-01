from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from mybots.media.repository import MediaRepository
from mybots.sources.models import ResolvedContent


@dataclass(frozen=True, slots=True)
class PersistedContent:
    collection_id: UUID | None
    media_item_ids: list[UUID]


class MediaService:
    def __init__(self, repository: MediaRepository) -> None:
        self.repository = repository

    async def persist_resolved_content(
        self,
        session: AsyncSession,
        content: ResolvedContent,
        request_item_id: UUID,
        source_id: UUID | None,
        *,
        transient: bool = False,
    ) -> PersistedContent:
        collection = None
        if content.content_type == "collection":
            collection = await self.repository.get_or_create_collection(
                session,
                request_item_id=request_item_id,
                source_id=source_id,
                kind=content.collection_kind,
                external_id=content.external_id,
                canonical_url=content.canonical_url,
                title=content.title,
                description=content.description,
                author=content.author,
                metadata=content.metadata,
            )
        ids: list[UUID] = []
        for item in content.items:
            row = await self.repository.get_or_create_resolved_item(
                session,
                request_item_id=request_item_id,
                position=item.position,
                source_id=source_id,
                # A transient download belongs to exactly one request position.
                # Keep retries idempotent via the origin, without sharing files
                # with a concurrent download or an existing library entry.
                external_id=None if transient else item.external_id,
                kind=item.media_kind,
                canonical_url=str(item.metadata.get("url", content.canonical_url)),
                title=item.title,
                description=content.description if content.content_type == "single" else None,
                author=content.author,
                metadata={**item.metadata, "source_item_id": item.external_id}
                if transient and item.external_id and item.media_kind == "video"
                else item.metadata,
                original=content.canonical_url,
                normalized=content.canonical_url,
                duration_ms=item.duration_ms,
                published_at=content.published_at if content.content_type == "single" else None,
            )
            if collection:
                await self.repository.link_collection_item(
                    session, collection.id, row.id, item.position
                )
            ids.append(row.id)
        return PersistedContent(collection.id if collection else None, ids)
