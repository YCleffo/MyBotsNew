"""Application boundary between durable job outcomes and domain aggregates."""

from __future__ import annotations

from typing import TYPE_CHECKING, Protocol
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.db.models.delivery import DeliveryRow
from mybots.db.models.downloads import DownloadRequestItemRow
from mybots.db.models.jobs import JobRow
from mybots.db.models.media import MediaAssetRow
from mybots.downloads.models import DownloadItemStatus
from mybots.jobs.service import JobService
from mybots.telegram.buttons import finish_button

if TYPE_CHECKING:
    from mybots.db.repositories.delivery import DeliveryRepositoryImpl
    from mybots.downloads.service import DownloadRequestService


_SAFE_DOWNLOAD_ERRORS = {
    "remote_rejected": "Remote asset was rejected",
    "remote_http_retryable": "Remote server remained unavailable",
    "remote_network": "Remote network remained unavailable",
    "invalid_media": "Downloaded content is not valid media",
    "collection_size_limit_exceeded": "Collection exceeds configured total size limit",
    "job_timeout": "Download timed out",
    "source_not_supported": "No source adapter supports this URL",
    "request_item_not_found": "Request item was not found",
    "source_access_auth_required": "The source requires sign-in",
    "source_access_auth_expired": "The source session has expired",
    "source_access_private_or_restricted": "Source access is restricted",
    "source_access_not_found": "The publication is unavailable",
    "source_access_rate_limited": "The source is rate limiting requests",
    "source_access_temporary_block": "The source temporarily blocked downloads",
    "source_access_challenge_required": "The source requires account verification",
    "source_access_network": "Could not reach the source",
    "source_audio_unavailable": "No audio track is available",
}

_ASSET_ERRORS = {
    *_SAFE_DOWNLOAD_ERRORS,
    "music_not_found",
    "music_catalog_unavailable",
    "music_preview_only",
    "music_audio_invalid",
    "music_audio_too_large",
    "spotify_not_found",
    "spotify_metadata_unavailable",
    "spotify_url_invalid",
    "soundcloud_not_found",
    "soundcloud_metadata_unavailable",
    "soundcloud_url_invalid",
    "media_transcode_failed",
    "asset_size_limit_exceeded",
    "youtube_asset_too_large",
}


class JobTerminalObserver(Protocol):
    async def reconcile_job(self, session: AsyncSession, job_id: UUID) -> None: ...


class JobTerminalReconciler:
    """Apply terminal job outcomes atomically and sweep outcomes from other processes."""

    def __init__(
        self,
        download_service: DownloadRequestService,
        delivery_repository: DeliveryRepositoryImpl,
        jobs: JobService | None = None,
    ) -> None:
        self.download_service = download_service
        self.delivery_repository = delivery_repository
        self.jobs = jobs

    async def reconcile_job(self, session: AsyncSession, job_id: UUID) -> None:
        job = await session.get(JobRow, job_id)
        if job is None or job.status not in {"succeeded", "failed", "cancelled"}:
            return
        if self.jobs and job.status == "succeeded" and job.type in {"audio_send", "delivery"}:
            await finish_button(session, self.jobs, job)
        if job.type == "asset_acquisition" and job.request_item_id is not None:
            if job.status == "failed":
                raw_asset_id = job.payload.get("asset_id")
                if isinstance(raw_asset_id, str):
                    asset = await session.get(MediaAssetRow, UUID(raw_asset_id))
                    if asset is not None and asset.state != "available":
                        asset.state = "failed"
            item = (
                await session.execute(
                    select(DownloadRequestItemRow)
                    .where(DownloadRequestItemRow.id == job.request_item_id)
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if item is None or item.status in {"completed", "failed", "cancelled"}:
                return
            children = (
                await session.execute(
                    select(JobRow.status, JobRow.last_error_code)
                    .where(
                        JobRow.type == "asset_acquisition",
                        JobRow.request_item_id == item.id,
                    )
                    .order_by(JobRow.created_at, JobRow.id)
                )
            ).all()
            statuses = {status for status, _ in children}
            if not statuses or any(
                status in {"pending", "leased", "running", "retry_wait"} for status in statuses
            ):
                return
            target = (
                DownloadItemStatus.FAILED
                if "failed" in statuses
                else DownloadItemStatus.CANCELLED
                if "cancelled" in statuses
                else DownloadItemStatus.COMPLETED
            )
            # The last job to finish may be a successful sibling of the failed asset.
            error = None
            if target == DownloadItemStatus.FAILED:
                error = next(
                    (
                        code
                        for status, code in children
                        if status == "failed" and code in _ASSET_ERRORS
                    ),
                    "asset_acquisition_failed",
                )
            await self.download_service.transition_item_status(
                session,
                item.id,
                target,
                error_code=error,
                error_message=_SAFE_DOWNLOAD_ERRORS.get(
                    error, "One or more media assets could not be acquired"
                )
                if error
                else None,
            )
            return
        if job.type == "download" and job.request_item_id is not None:
            if job.status == "succeeded":
                return
            item = await session.get(DownloadRequestItemRow, job.request_item_id)
            if item is not None and item.status not in {"completed", "failed", "cancelled"}:
                await self.download_service.transition_item_status(
                    session,
                    item.id,
                    DownloadItemStatus.FAILED
                    if job.status == "failed"
                    else DownloadItemStatus.CANCELLED,
                    error_code=job.last_error_code or "download_job_failed"
                    if job.status == "failed"
                    else None,
                    error_message=_SAFE_DOWNLOAD_ERRORS.get(
                        job.last_error_code or "", "Download failed"
                    )
                    if job.status == "failed"
                    else None,
                )
        elif job.type == "delivery":
            delivery = (
                await session.execute(select(DeliveryRow).where(DeliveryRow.job_id == job.id))
            ).scalar_one_or_none()
            if delivery is not None and delivery.status not in {"sent", "failed", "cancelled"}:
                if job.status == "cancelled":
                    await self.delivery_repository.mark_cancelled(session, delivery.id)
                else:
                    await self.delivery_repository.mark_failed(
                        session,
                        delivery.id,
                        job.last_error_code or "delivery_job_failed",
                        "Telegram delivery failed",
                    )

    async def reconcile(self, session: AsyncSession) -> int:
        download_ids = (
            (
                await session.execute(
                    select(JobRow.id)
                    .join(
                        DownloadRequestItemRow, DownloadRequestItemRow.id == JobRow.request_item_id
                    )
                    .where(
                        JobRow.type == "download",
                        JobRow.status.in_(["failed", "cancelled"]),
                        DownloadRequestItemRow.status.not_in(["completed", "failed", "cancelled"]),
                    )
                )
            )
            .scalars()
            .all()
        )
        asset_ids = (
            (
                await session.execute(
                    select(JobRow.id)
                    .join(
                        DownloadRequestItemRow, DownloadRequestItemRow.id == JobRow.request_item_id
                    )
                    .where(
                        JobRow.type == "asset_acquisition",
                        JobRow.status.in_(["succeeded", "failed", "cancelled"]),
                        DownloadRequestItemRow.status == "running",
                    )
                )
            )
            .scalars()
            .all()
        )
        delivery_ids = (
            (
                await session.execute(
                    select(JobRow.id)
                    .join(DeliveryRow, DeliveryRow.job_id == JobRow.id)
                    .where(
                        JobRow.type == "delivery",
                        JobRow.status.in_(["failed", "cancelled"]),
                        DeliveryRow.status.not_in(["sent", "failed", "cancelled"]),
                    )
                )
            )
            .scalars()
            .all()
        )
        ids = [*download_ids, *asset_ids, *delivery_ids]
        for job_id in ids:
            await self.reconcile_job(session, job_id)
        return len(ids)
