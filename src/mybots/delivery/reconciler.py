from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.db.models.delivery import DeliveryRow
from mybots.db.models.downloads import DownloadRequestItemRow, DownloadRequestRow
from mybots.db.models.media import MediaAssetRow, MediaItemRow, MediaOriginRow
from mybots.db.repositories.delivery import DeliveryRepositoryImpl
from mybots.jobs.models import JobResourceClass
from mybots.jobs.service import JobService


class DeliveryReconciler:
    def __init__(self, repository: DeliveryRepositoryImpl, jobs: JobService) -> None:
        self.repository, self.jobs = repository, jobs

    async def reconcile(self, session: AsyncSession) -> int:
        rows = (
            await session.execute(
                select(DeliveryRow, DownloadRequestRow.status)
                .join(DownloadRequestRow, DownloadRequestRow.id == DeliveryRow.download_request_id)
                .where(DeliveryRow.status == "pending")
                .where(
                    DownloadRequestRow.status.in_(
                        ["completed", "partially_completed", "failed", "cancelled"]
                    )
                )
                .with_for_update(skip_locked=True)
            )
        ).all()
        count = 0
        for delivery, request_status in rows:
            if request_status == "cancelled":
                await self.repository.mark_cancelled(session, delivery.id)
                count += 1
                continue
            assets = (
                await session.execute(
                    select(
                        MediaAssetRow,
                        MediaItemRow,
                        DownloadRequestItemRow.position,
                        MediaOriginRow.resolved_position,
                        DownloadRequestItemRow.action,
                    )
                    .join(MediaItemRow, MediaItemRow.id == MediaAssetRow.media_item_id)
                    .join(MediaOriginRow, MediaOriginRow.media_item_id == MediaItemRow.id)
                    .join(
                        DownloadRequestItemRow,
                        DownloadRequestItemRow.id == MediaOriginRow.request_item_id,
                    )
                    .where(
                        DownloadRequestItemRow.request_id == delivery.download_request_id,
                        MediaAssetRow.state == "available",
                    )
                    .order_by(DownloadRequestItemRow.position, MediaOriginRow.resolved_position)
                )
            ).all()
            assets = [
                row
                for row in assets
                if not row[0].variant_key.startswith("youtube_")
                or row[0].variant_key
                == (
                    "youtube_audio"
                    if row[4] == "audio"
                    else "youtube_thumbnail"
                    if row[4] == "image"
                    else "youtube_video"
                )
            ]
            if request_status in {"failed", "partially_completed"} and not assets:
                job, _ = await self.jobs.enqueue(
                    session,
                    "delivery",
                    JobResourceClass.TELEGRAM,
                    f"delivery:{delivery.id}",
                    {"delivery_id": str(delivery.id), "message_only": "failed"},
                    owner_user_id=delivery.user_id,
                    request_id=delivery.download_request_id,
                )
                await self.repository.set_planned(session, delivery.id, "document")
                await self.repository.set_queued(session, delivery.id, job.id)
                count += 1
                continue
            if not assets:
                continue
            populated = [
                (asset.id, index, (item.title or "")[:900] or None)
                for index, (asset, item, _request_pos, _resolved_pos, _action) in enumerate(
                    assets, 1
                )
            ]
            await self.repository.populate_items(session, delivery.id, populated)
            job, _ = await self.jobs.enqueue(
                session,
                "delivery",
                JobResourceClass.TELEGRAM,
                f"delivery:{delivery.id}",
                {
                    "delivery_id": str(delivery.id),
                    "partial": request_status == "partially_completed",
                },
                owner_user_id=delivery.user_id,
                request_id=delivery.download_request_id,
            )
            first_asset = assets[0][0]
            first_kind = (
                "audio"
                if first_asset.variant_key == "youtube_audio"
                else "image"
                if first_asset.variant_key == "youtube_thumbnail"
                else assets[0][1].kind
            )
            single_kind = {"image": "photo", "video": "video", "audio": "audio"}.get(
                first_kind, "document"
            )
            await self.repository.set_planned(
                session, delivery.id, "media_group" if len(assets) > 1 else single_kind
            )
            await self.repository.set_queued(session, delivery.id, job.id)
            count += 1
        return count
