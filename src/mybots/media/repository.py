from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.core.ids import new_id
from mybots.db.models.media import (
    MediaAssetRow,
    MediaCollectionItemRow,
    MediaCollectionRow,
    MediaItemRow,
    MediaOriginRow,
)
from mybots.media.probe import MediaInspectionResult


def now() -> datetime:
    return datetime.now(UTC)


class MediaRepository:
    async def get_or_create_resolved_item(
        self,
        session: AsyncSession,
        *,
        request_item_id: UUID,
        position: int,
        source_id: UUID | None,
        external_id: str | None,
        kind: str,
        canonical_url: str,
        title: str | None,
        description: str | None,
        author: str | None,
        metadata: Mapping[str, object],
        original: str,
        normalized: str,
        duration_ms: int | None = None,
        published_at: datetime | None = None,
    ) -> MediaItemRow:
        """Atomically return the item authoritative for a resolved position.

        The advisory transaction lock closes the select/create race without creating a
        loser item.  The unique origin index remains the durable invariant.
        """
        lock_key = f"media-origin:{request_item_id}:{position}"
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"), {"key": lock_key}
        )
        origin = (
            await session.execute(
                select(MediaOriginRow).where(
                    MediaOriginRow.request_item_id == request_item_id,
                    MediaOriginRow.resolved_position == position,
                )
            )
        ).scalar_one_or_none()
        if origin is not None:
            return await session.get_one(MediaItemRow, origin.media_item_id)

        if source_id is not None and external_id is not None:
            stmt = (
                insert(MediaItemRow)
                .values(
                    id=new_id(),
                    source_id=source_id,
                    external_id=external_id,
                    kind=kind,
                    canonical_url=canonical_url,
                    title=title,
                    description=description,
                    author_name=author,
                    metadata_=metadata,
                    duration_ms=duration_ms,
                    published_at=published_at,
                    created_at=now(),
                    updated_at=now(),
                )
                .on_conflict_do_nothing(index_elements=["source_id", "external_id"])
            )
            await session.execute(stmt)
            item = (
                await session.execute(
                    select(MediaItemRow).where(
                        MediaItemRow.source_id == source_id,
                        MediaItemRow.external_id == external_id,
                    )
                )
            ).scalar_one()
        else:
            item = MediaItemRow(
                id=new_id(),
                source_id=source_id,
                external_id=external_id,
                kind=kind,
                canonical_url=canonical_url,
                title=title,
                description=description,
                author_name=author,
                metadata_=metadata,
                duration_ms=duration_ms,
                published_at=published_at,
                created_at=now(),
                updated_at=now(),
            )
            session.add(item)
            await session.flush()
        await self.persist_origin(
            session,
            media_item_id=item.id,
            request_item_id=request_item_id,
            source_id=source_id,
            position=position,
            original=original,
            normalized=normalized,
        )
        return item

    async def get_or_create_item(
        self,
        session: AsyncSession,
        *,
        source_id: UUID | None,
        external_id: str | None,
        kind: str,
        canonical_url: str,
        title: str | None,
        description: str | None,
        author: str | None,
        metadata: Mapping[str, object],
    ) -> MediaItemRow:
        stmt = insert(MediaItemRow).values(
            id=new_id(),
            source_id=source_id,
            external_id=external_id,
            kind=kind,
            canonical_url=canonical_url,
            title=title,
            description=description,
            author_name=author,
            metadata_=metadata,
            created_at=now(),
            updated_at=now(),
        )
        if source_id and external_id:
            stmt = stmt.on_conflict_do_nothing(index_elements=["source_id", "external_id"])
        await session.execute(stmt)
        query = (
            select(MediaItemRow).where(
                MediaItemRow.source_id == source_id, MediaItemRow.external_id == external_id
            )
            if source_id and external_id
            else select(MediaItemRow).where(MediaItemRow.canonical_url == canonical_url)
        )
        return (await session.execute(query)).scalar_one()

    async def get_or_create_collection(
        self,
        session: AsyncSession,
        *,
        request_item_id: UUID,
        source_id: UUID | None,
        kind: str,
        external_id: str | None = None,
        canonical_url: str,
        title: str | None,
        description: str | None,
        author: str | None,
        metadata: Mapping[str, object],
    ) -> MediaCollectionRow:
        stmt = (
            insert(MediaCollectionRow)
            .values(
                id=new_id(),
                request_item_id=request_item_id,
                source_id=source_id,
                kind=kind,
                external_id=external_id,
                canonical_url=canonical_url,
                title=title,
                description=description,
                author_name=author,
                metadata_=metadata,
                created_at=now(),
                updated_at=now(),
            )
            .on_conflict_do_nothing(
                index_elements=["request_item_id"],
                index_where=MediaCollectionRow.request_item_id.is_not(None),
            )
        )
        await session.execute(stmt)
        return (
            await session.execute(
                select(MediaCollectionRow).where(
                    MediaCollectionRow.request_item_id == request_item_id
                )
            )
        ).scalar_one()

    async def persist_origin(
        self,
        session: AsyncSession,
        *,
        media_item_id: UUID,
        request_item_id: UUID,
        source_id: UUID | None,
        position: int,
        original: str,
        normalized: str,
    ) -> MediaOriginRow:
        import hashlib

        digest = hashlib.sha256(normalized.encode()).hexdigest()
        stmt = (
            insert(MediaOriginRow)
            .values(
                id=new_id(),
                media_item_id=media_item_id,
                request_item_id=request_item_id,
                source_id=source_id,
                origin_kind="url",
                origin_ref=original,
                normalized_ref=normalized,
                origin_hash=digest,
                resolved_position=position,
                metadata_={},
                observed_at=now(),
                created_at=now(),
            )
            .on_conflict_do_nothing(
                index_elements=["request_item_id", "resolved_position"],
                index_where=MediaOriginRow.request_item_id.is_not(None),
            )
        )
        await session.execute(stmt)
        return (
            await session.execute(
                select(MediaOriginRow).where(
                    MediaOriginRow.request_item_id == request_item_id,
                    MediaOriginRow.resolved_position == position,
                )
            )
        ).scalar_one()

    async def link_collection_item(
        self, session: AsyncSession, collection_id: UUID, media_item_id: UUID, position: int
    ) -> None:
        await session.execute(
            insert(MediaCollectionItemRow)
            .values(
                collection_id=collection_id,
                media_item_id=media_item_id,
                position=position,
                metadata_={},
            )
            .on_conflict_do_nothing()
        )

    async def reserve_asset(
        self,
        session: AsyncSession,
        media_item_id: UUID,
        variant_key: str,
        storage_key: str,
        asset_role: str,
        kind: str,
        media_kind: str,
    ) -> MediaAssetRow:
        valid_asset_kinds = {
            "original",
            "normalized",
            "remuxed",
            "transcoded",
            "audio",
            "video_note",
            "thumbnail",
            "cover",
            "subtitle",
            "metadata",
        }
        eff_kind = kind if kind in valid_asset_kinds else "original"
        valid_media_kinds = {"video", "audio", "image", "animation", "document", "unknown"}
        eff_media_kind = (
            media_kind
            if media_kind in valid_media_kinds
            else ("image" if kind in ("thumbnail", "cover", "image") else "video")
        )

        await session.execute(
            insert(MediaAssetRow)
            .values(
                id=new_id(),
                media_item_id=media_item_id,
                kind=eff_kind,
                media_kind=eff_media_kind,
                asset_role=asset_role or "original",
                state="creating",
                variant_key=variant_key,
                storage_key=storage_key,
                filename=variant_key,
                ffprobe={},
                created_at=now(),
            )
            .on_conflict_do_nothing(index_elements=["media_item_id", "variant_key"])
        )
        return (
            await session.execute(
                select(MediaAssetRow).where(
                    MediaAssetRow.media_item_id == media_item_id,
                    MediaAssetRow.variant_key == variant_key,
                )
            )
        ).scalar_one()

    async def mark_asset_available(
        self,
        session: AsyncSession,
        asset_id: UUID,
        *,
        size_bytes: int,
        sha256: str,
        mime_type: str | None,
        inspection: MediaInspectionResult | None = None,
    ) -> None:
        values: dict[str, object] = {
            "state": "available",
            "size_bytes": size_bytes,
            "sha256": sha256,
            "mime_type": mime_type,
            "available_at": now(),
        }
        if inspection is not None:
            for field in (
                "container",
                "video_codec",
                "audio_codec",
                "pixel_format",
                "width",
                "height",
                "duration_ms",
                "bitrate_bps",
            ):
                values[field] = getattr(inspection, field)
            values["ffprobe"] = inspection.raw_probe or {}
            values["mime_type"] = inspection.mime_type or mime_type
        await session.execute(
            update(MediaAssetRow).where(MediaAssetRow.id == asset_id).values(**values)
        )

    async def mark_asset_failed(self, session: AsyncSession, asset_id: UUID) -> None:
        await session.execute(
            update(MediaAssetRow)
            .where(MediaAssetRow.id == asset_id, MediaAssetRow.state == "creating")
            .values(state="failed")
        )

    async def mark_asset_creating(self, session: AsyncSession, asset_id: UUID) -> None:
        await session.execute(
            update(MediaAssetRow)
            .where(MediaAssetRow.id == asset_id)
            .values(state="creating", size_bytes=None, available_at=None)
        )
