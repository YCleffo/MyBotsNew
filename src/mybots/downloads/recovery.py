"""Recover one video from an owned request without creating a second delivery."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from pathlib import Path
from uuid import UUID

from sqlalchemy import select

from mybots.db.models.downloads import DownloadRequestItemRow, DownloadRequestRow
from mybots.db.models.jobs import JobRow
from mybots.db.models.media import MediaAssetRow, MediaItemRow, MediaOriginRow
from mybots.downloads.handler import DownloadJobHandler
from mybots.downloads.quality import VideoQuality
from mybots.sources.models import DownloadContext


async def recover_video(
    downloads: DownloadJobHandler,
    stack: AsyncExitStack,
    owner: UUID,
    request_id: UUID,
    asset: MediaAssetRow,
    limit: int,
) -> Path | None:
    async with downloads.sessions() as db:
        row = (
            await db.execute(
                select(DownloadRequestItemRow, MediaItemRow, MediaOriginRow.resolved_position)
                .select_from(DownloadRequestItemRow)
                .join(
                    DownloadRequestRow, DownloadRequestRow.id == DownloadRequestItemRow.request_id
                )
                .join(MediaOriginRow, MediaOriginRow.request_item_id == DownloadRequestItemRow.id)
                .join(MediaItemRow, MediaItemRow.id == MediaOriginRow.media_item_id)
                .where(
                    DownloadRequestRow.user_id == owner,
                    DownloadRequestRow.id == request_id,
                    DownloadRequestItemRow.status == "completed",
                    MediaItemRow.id == asset.media_item_id,
                    MediaItemRow.kind == "video",
                )
                .order_by(DownloadRequestItemRow.position, MediaOriginRow.resolved_position)
            )
        ).first()
        if not row:
            return None
        item, media, position = row
        match = downloads.sources.match_source(
            item.original_url, await downloads.source_repository.list_all(db)
        )
        if not match or match[0].id != item.source_id:
            return None
        source, adapter = match
        allowed = await downloads.auth_allowed(db, request_id, source.adapter_key)
        if item.options.get("operator_auth") and not allowed:
            return None
        ctx = DownloadContext(
            item.id,
            item.original_url,
            item.normalized_url or item.original_url,
            "auto" if item.action == "document" else item.action,
            allow_operator_auth=allowed,
            as_document=item.action == "document",
            video_quality=VideoQuality.stored(item.options.get("video_quality")),
        )
        # Transient assets intentionally do not share a media external_id. Older
        # carousel jobs still carry the provider's stable slide ID in the fetch intent.
        external = media.external_id or media.metadata_.get("source_item_id")
        if not external:
            external = await db.scalar(
                select(JobRow.payload["spec"]["metadata"]["item_id"].astext).where(
                    JobRow.type == "asset_acquisition",
                    JobRow.idempotency_key == f"asset:{item.id}:{asset.id}",
                )
            )
        canonical = media.canonical_url

    # Never use a URL supplied by callback data or replay a stale CDN signature.
    resolved = await adapter.resolve(ctx)
    for entry in resolved.items:
        if entry.media_kind != "video":
            continue
        if external:
            if entry.external_id != external:
                continue
        elif entry.position != position or (
            canonical and entry.metadata.get("url", resolved.canonical_url) != canonical
        ):
            continue
        spec = next(
            (v.fetch_spec for v in entry.variants if v.kind == "video" and v.fetch_spec), None
        )
        if not spec or (spec.auth_profile and not allowed):
            return None
        bound = min(
            limit,
            spec.max_bytes or limit,
            resolved.max_total_bytes or limit,
            downloads.max_total_bytes_per_item or limit,
        )
        async with downloads.fetch_backends.require(spec.backend_key).stream(spec) as response:

            async def chunks(max_bytes: int) -> AsyncIterator[bytes]:
                total = 0
                async for piece in response.chunks:
                    total += len(piece)
                    if total > max_bytes:
                        raise ValueError("Video size limit exceeded")
                    yield piece

            path, size, _ = await stack.enter_async_context(
                downloads.storage.stage_async_stream(chunks(bound))
            )
        return path if size else None
    return None
