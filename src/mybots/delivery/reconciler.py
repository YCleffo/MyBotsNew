from __future__ import annotations

import secrets
import uuid
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.core.presentation import ResultAsset, ResultPresentationBuilder
from mybots.db.models.core import TelegramIdentityRow
from mybots.db.models.delivery import DeliveryRow
from mybots.db.models.downloads import DownloadRequestItemRow, DownloadRequestRow
from mybots.db.models.media import MediaAssetRow, MediaCollectionRow, MediaItemRow, MediaOriginRow
from mybots.db.models.sources import SourceRow
from mybots.db.models.telegram import TelegramActionTokenRow
from mybots.db.repositories.delivery import DeliveryRepositoryImpl
from mybots.jobs.models import JobResourceClass
from mybots.jobs.service import JobService


class DeliveryReconciler:
    def __init__(self, repository: DeliveryRepositoryImpl, jobs: JobService) -> None:
        self.repository, self.jobs = repository, jobs

    async def reconcile(self, session: AsyncSession, request_id: UUID | None = None) -> int:
        query = (
            select(DeliveryRow, DownloadRequestRow.status)
            .join(DownloadRequestRow, DownloadRequestRow.id == DeliveryRow.download_request_id)
            .where(DeliveryRow.status == "pending")
            .where(
                DownloadRequestRow.status.in_(
                    ["completed", "partially_completed", "failed", "cancelled"]
                )
            )
        )
        if request_id is not None:
            query = query.where(DeliveryRow.download_request_id == request_id)
        rows = (await session.execute(query.with_for_update(skip_locked=True))).all()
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
                if (
                    row[0].media_kind == row[4]
                    if row[4] in {"audio", "image", "video"}
                    else row[0].kind not in {"thumbnail", "cover", "subtitle", "metadata"}
                )
            ]
            if request_status in {"failed", "partially_completed"} and not assets:
                error_code = await session.scalar(
                    select(DownloadRequestItemRow.error_code)
                    .where(
                        DownloadRequestItemRow.request_id == delivery.download_request_id,
                        DownloadRequestItemRow.error_code.is_not(None),
                    )
                    .order_by(DownloadRequestItemRow.position)
                    .limit(1)
                )
                job, _ = await self.jobs.enqueue(
                    session,
                    "delivery",
                    JobResourceClass.TELEGRAM,
                    f"delivery:{delivery.id}",
                    {
                        "delivery_id": str(delivery.id),
                        "message_only": "failed",
                        "error_code": error_code,
                    },
                    priority=20,
                    owner_user_id=delivery.user_id,
                    request_id=delivery.download_request_id,
                )
                await self.repository.set_planned(session, delivery.id, "document")
                await self.repository.set_queued(session, delivery.id, job.id)
                count += 1
                continue
            if not assets:
                continue

            first_item = assets[0][1]
            first_asset = assets[0][0]

            source_row = (
                await session.get(SourceRow, first_item.source_id) if first_item.source_id else None
            )

            result_assets = [
                ResultAsset(
                    asset_id=asset.id,
                    media_kind=asset.media_kind,
                    asset_role=asset.asset_role or "original",
                    mime_type=asset.mime_type,
                    size_bytes=asset.size_bytes,
                    duration_ms=asset.duration_ms,
                    filename=asset.storage_key.rsplit("/", 1)[-1],
                    position=index,
                    has_audio=(asset.audio_codec is not None) if asset.ffprobe else None,
                )
                for index, (asset, _item, _req_pos, _res_pos, _act) in enumerate(assets, 1)
            ]

            # Read the exact link submitted for this request item.
            origin_row = (
                (
                    await session.execute(
                        select(MediaOriginRow)
                        .join(
                            DownloadRequestItemRow,
                            DownloadRequestItemRow.id == MediaOriginRow.request_item_id,
                        )
                        .where(
                            MediaOriginRow.media_item_id == first_item.id,
                            DownloadRequestItemRow.request_id == delivery.download_request_id,
                        )
                        .order_by(DownloadRequestItemRow.position, MediaOriginRow.resolved_position)
                    )
                )
                .scalars()
                .first()
            )
            request_item = None
            if origin_row is not None and origin_row.request_item_id is not None:
                request_item = await session.get(DownloadRequestItemRow, origin_row.request_item_id)
            elif delivery.download_request_id:
                request_item = (
                    (
                        await session.execute(
                            select(DownloadRequestItemRow)
                            .where(
                                DownloadRequestItemRow.request_id == delivery.download_request_id
                            )
                            .order_by(DownloadRequestItemRow.position.asc())
                        )
                    )
                    .scalars()
                    .first()
                )

            collection = None
            if origin_row is not None and origin_row.request_item_id is not None:
                collection = await session.scalar(
                    select(MediaCollectionRow).where(
                        MediaCollectionRow.request_item_id == origin_row.request_item_id
                    )
                )
            description = collection.description if collection else first_item.description
            presentation = ResultPresentationBuilder.build(
                request_id=delivery.download_request_id or delivery.id,
                source_key=source_row.key if source_row else "web",
                source_title=source_row.title if source_row else None,
                original_url=request_item.original_url
                if request_item
                else first_item.canonical_url or "",
                canonical_url=collection.canonical_url if collection else first_item.canonical_url,
                content_kind="collection" if collection else "single",
                collection_kind=collection.kind if collection else None,
                title=collection.title if collection else first_item.title,
                description=description,
                author=collection.author_name if collection else first_item.author_name,
                assets=result_assets,
            )

            caption_html, description_truncated = presentation.build_telegram_html_caption()

            # Resolve user telegram identity for action tokens
            identity = (
                await session.execute(
                    select(TelegramIdentityRow).where(
                        TelegramIdentityRow.user_id == delivery.user_id
                    )
                )
            ).scalar_one_or_none()
            telegram_user_id = (
                identity.telegram_user_id
                if identity is not None
                else (delivery.telegram_chat_id or 0)
            )

            now = datetime.now(UTC)
            token_expires_at = now + timedelta(days=7)
            actions_payload: list[dict[str, str]] = []

            # 1. Action: "Описание"
            if description_truncated and description and description.strip():
                desc_token = secrets.token_urlsafe(16)
                token_row = TelegramActionTokenRow(
                    id=uuid.uuid4(),
                    token=desc_token,
                    action_kind="description",
                    user_id=delivery.user_id,
                    telegram_user_id=telegram_user_id,
                    chat_id=delivery.telegram_chat_id or 0,
                    delivery_id=delivery.id,
                    request_id=delivery.download_request_id,
                    media_item_id=first_item.id,
                    asset_id=None,
                    created_at=now,
                    expires_at=token_expires_at,
                )
                session.add(token_row)
                actions_payload.append(
                    {"kind": "description", "token": desc_token, "text": "Описание"}
                )

            # 2. Action: "Аудио"
            audio_result = next(
                (asset for asset in presentation.assets if asset.supports_audio), None
            )
            if audio_result is not None:
                audio_asset, audio_item, *_ = assets[audio_result.position - 1]
                audio_token = secrets.token_urlsafe(16)
                audio_token_row = TelegramActionTokenRow(
                    id=uuid.uuid4(),
                    token=audio_token,
                    action_kind="audio",
                    user_id=delivery.user_id,
                    telegram_user_id=telegram_user_id,
                    chat_id=delivery.telegram_chat_id or 0,
                    delivery_id=delivery.id,
                    request_id=delivery.download_request_id,
                    media_item_id=audio_item.id,
                    asset_id=audio_asset.id,
                    created_at=now,
                    expires_at=token_expires_at,
                )
                session.add(audio_token_row)
                actions_payload.append({"kind": "audio", "token": audio_token, "text": "Аудио"})

            populated = [
                (asset.id, index, caption_html if index == 1 else None)
                for index, (asset, _item, _request_pos, _resolved_pos, _action) in enumerate(
                    assets, 1
                )
            ]
            await self.repository.populate_items(session, delivery.id, populated)

            job_payload: dict[str, object] = {
                "delivery_id": str(delivery.id),
                "partial": request_status in {"partially_completed", "failed"},
            }
            if actions_payload:
                job_payload["actions"] = actions_payload

            job, _ = await self.jobs.enqueue(
                session,
                "delivery",
                JobResourceClass.TELEGRAM,
                f"delivery:{delivery.id}",
                job_payload,
                priority=20,
                owner_user_id=delivery.user_id,
                request_id=delivery.download_request_id,
            )
            first_kind = first_asset.media_kind
            single_kind = {"image": "photo", "video": "video", "audio": "audio"}.get(
                first_kind, "document"
            )
            await self.repository.set_planned(
                session, delivery.id, "media_group" if len(assets) > 1 else single_kind
            )
            await self.repository.set_queued(session, delivery.id, job.id)
            count += 1
        return count
