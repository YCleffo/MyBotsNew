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
    ) -> PersistedContent:
        collection = None
        if content.content_type == "collection":
            collection = await self.repository.get_or_create_collection(
                session,
                request_item_id=request_item_id,
                source_id=source_id,
                kind="gallery",
                canonical_url=content.canonical_url,
                title=content.title,
                description=content.description,
                author=content.author,
                metadata=content.metadata,
            )
        ids: list[UUID] = []
        for item in content.items:
            row = await self.repository.get_or_create_item(
                session,
                source_id=source_id,
                external_id=item.external_id,
                kind=item.media_kind,
                canonical_url=content.canonical_url
                if len(content.items) == 1
                else str(item.metadata.get("url", content.canonical_url)),
                title=item.title,
                description=None,
                author=content.author,
                metadata=item.metadata,
            )
            await self.repository.persist_origin(
                session,
                media_item_id=row.id,
                request_item_id=request_item_id,
                source_id=source_id,
                position=item.position,
                original=content.canonical_url,
                normalized=content.canonical_url,
            )
            if collection:
                await self.repository.link_collection_item(
                    session, collection.id, row.id, item.position
                )
            ids.append(row.id)
        return PersistedContent(collection.id if collection else None, ids)
