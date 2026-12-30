"""Release request-local files only after their durable send has finished."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from uuid import UUID

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mybots.db.models.delivery import DeliveryRow
from mybots.db.models.downloads import DownloadRequestItemRow, DownloadRequestRow
from mybots.db.models.jobs import JobRow
from mybots.db.models.media import MediaAssetRow, MediaOriginRow
from mybots.storage.service import StorageService

log = structlog.get_logger(__name__)


async def release_transient(
    sessions: async_sessionmaker[AsyncSession],
    storage: StorageService,
    request_id: UUID | None = None,
) -> None:
    """Best effort after commit. The scheduler retries failed unlinks and interrupted sends."""
    request = DownloadRequestRow
    pending_delivery = (
        select(DeliveryRow.id)
        .where(
            DeliveryRow.download_request_id == request.id,
            DeliveryRow.status.in_(("pending", "queued", "sending")),
        )
        .exists()
    )
    acquiring = (
        select(JobRow.id)
        .where(
            JobRow.request_id == request.id,
            JobRow.type.in_(("download", "asset_acquisition")),
            JobRow.status.in_(("pending", "leased", "running", "retry_wait")),
        )
        .exists()
    )
    query = (
        select(MediaAssetRow)
        .join(MediaOriginRow, MediaOriginRow.media_item_id == MediaAssetRow.media_item_id)
        .join(DownloadRequestItemRow, DownloadRequestItemRow.id == MediaOriginRow.request_item_id)
        .join(request, request.id == DownloadRequestItemRow.request_id)
        .where(
            MediaAssetRow.storage_key.startswith("transient/"),
            MediaAssetRow.state != "deleted",
            request.status.in_(("completed", "partially_completed", "failed", "cancelled")),
            ~pending_delivery,
            ~acquiring,
        )
        .with_for_update(of=MediaAssetRow, skip_locked=True)
        .limit(200)
    )
    if request_id is not None:
        query = query.where(request.id == request_id)
    try:
        async with sessions.begin() as db:
            for asset in await db.scalars(query):
                try:
                    await asyncio.to_thread(storage.discard_transient, asset.storage_key)
                except (OSError, ValueError) as exc:
                    log.warning(
                        "transient_unlink_failed", asset_id=str(asset.id), reason=type(exc).__name__
                    )
                    continue
                asset.state = "deleted"
                asset.deleted_at = datetime.now(UTC)
        if request_id is None:
            await asyncio.to_thread(storage.prune_staging)
    except Exception as exc:
        # Cleanup must never turn a confirmed Telegram send into another attempt.
        log.warning("transient_cleanup_delayed", reason=type(exc).__name__)
