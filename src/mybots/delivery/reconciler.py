from __future__ import annotations

import secrets
import uuid
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import Nullable, select
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.core.presentation import ResultAsset, ResultPresentationBuilder
from mybots.db.models.core import TelegramIdentityRow
from mybots.db.models.delivery import DeliveryRow
from mybots.db.models.downloads import DownloadRequestItemRow, DownloadRequestRow
from mybots.db.models.media import MediaAssetRow, MediaCollectionRow, MediaItemRow, MediaOriginRow
from mybots.db.models.sources import SourceRow
from mybots.db.models.telegram import TelegramActionTokenRow
from mybots.db.repositories.delivery import DeliveryRepositoryImpl
from mybots.delivery.service import DeliveryService
from mybots.jobs.models import JobResourceClass
from mybots.jobs.service import JobService
from mybots.sources.bookmarks import bookmark_notice, track_link
from mybots.telegram.attribution import request_link
from mybots.workspace.library import linked_recording


class DeliveryReconciler:
    def __init__(
        self,
        repository: DeliveryRepositoryImpl,
        jobs: JobService,
        *,
        telegram_only: bool = False,
        deliveries: DeliveryService | None = None,
    ) -> None:
        self.repository, self.jobs = repository, jobs
        self.telegram_only = telegram_only
        self.deliveries = deliveries or DeliveryService(repository)

    async def reconcile(self, session: AsyncSession, request_id: UUID | None = None) -> int:
        query = (
            select(
                DeliveryRow,
                DownloadRequestRow.status,
                DownloadRequestRow.item_count,
                Nullable(DownloadRequestItemRow),
                Nullable(TelegramIdentityRow.telegram_user_id),
            )
            .join(DownloadRequestRow, DownloadRequestRow.id == DeliveryRow.download_request_id)
            .outerjoin(
                DownloadRequestItemRow,
                (DownloadRequestItemRow.request_id == DownloadRequestRow.id)
                & (DownloadRequestItemRow.position == 1),
            )
            .outerjoin(TelegramIdentityRow, TelegramIdentityRow.user_id == DeliveryRow.user_id)
            .where(DeliveryRow.status == "pending")
            .where(
                DownloadRequestRow.status.in_(
                    ["completed", "partially_completed", "failed", "cancelled"]
                )
            )
        )
        if request_id is not None:
            query = query.where(DeliveryRow.download_request_id == request_id)
        rows = (
            await session.execute(query.with_for_update(of=DeliveryRow, skip_locked=True))
        ).all()
        count = 0
        for delivery, request_status, item_count, requested, identity_id in rows:
            if request_status == "cancelled":
                await self.repository.mark_cancelled(session, delivery.id)
                count += 1
                continue
            note = requested is not None and requested.action == "video_note"
            as_document = requested is not None and requested.action == "document"
            # A request can contain unrelated links, including several from one site.
            # Keep attribution tied to the request item even when media was reused.
            origins = {
                item.id: (request_link(item, source), source, collection)
                for item, source, collection in await session.execute(
                    select(
                        DownloadRequestItemRow, Nullable(SourceRow), Nullable(MediaCollectionRow)
                    )
                    .outerjoin(SourceRow, SourceRow.id == DownloadRequestItemRow.source_id)
                    .outerjoin(
                        MediaCollectionRow,
                        MediaCollectionRow.request_item_id == DownloadRequestItemRow.id,
                    )
                    .where(DownloadRequestItemRow.request_id == delivery.download_request_id)
                )
            }
            assets = (
                await session.execute(
                    select(MediaAssetRow, MediaItemRow, DownloadRequestItemRow)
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
                    not isinstance(selected := row[2].options.get("selected_assets"), list)
                    or str(row[0].id) in selected
                )
                and (not note or row[0].media_kind == "video")
                and (
                    row[0].media_kind == row[2].action
                    if row[2].action in {"audio", "image", "video"}
                    else row[0].kind not in {"thumbnail", "cover", "subtitle", "metadata"}
                )
            ]
            if (
                request_status in {"completed", "partially_completed"}
                and not note
                and delivery.telegram_chat_id
            ):
                posts = (
                    await session.execute(
                        select(
                            MediaItemRow.description,
                            MediaItemRow.canonical_url,
                            MediaItemRow.metadata_["content_kind"].as_string(),
                            MediaItemRow.title,
                            DownloadRequestItemRow.id,
                        )
                        .join(MediaOriginRow, MediaOriginRow.media_item_id == MediaItemRow.id)
                        .join(
                            DownloadRequestItemRow,
                            DownloadRequestItemRow.id == MediaOriginRow.request_item_id,
                        )
                        .where(
                            DownloadRequestItemRow.request_id == delivery.download_request_id,
                            DownloadRequestItemRow.status == "completed",
                            MediaItemRow.metadata_["text_only"].as_boolean().is_(True),
                        )
                        .order_by(DownloadRequestItemRow.position, MediaOriginRow.resolved_position)
                    )
                ).all()
                if (
                    not self.telegram_only
                    and not assets
                    and item_count == 1
                    and len(posts) == 1
                    and request_status == "completed"
                    and posts[0][2] == "bookmark"
                    and requested
                    and requested.action in {"auto", "audio", "document", "all"}
                    and identity_id == delivery.telegram_chat_id
                    and (track := track_link(posts[0][1] or ""))
                ):
                    # A personal attachment never becomes an asset of a shared source item.
                    linked = await linked_recording(session, delivery.user_id, track.key)
                    if linked:
                        await self.deliveries.enqueue_assets(
                            session,
                            self.jobs,
                            delivery_id=delivery.id,
                            user_id=delivery.user_id,
                            items=[(linked, 1, track.caption())],
                            first_kind="audio",
                            request_id=delivery.download_request_id,
                            as_document=as_document,
                            library_track=True,
                        )
                        count += 1
                        continue
                messages: list[str] = []
                for post, url, kind, title, origin_id in posts:
                    body = (
                        bookmark_notice(
                            url or "", title or "Музыка", library=not self.telegram_only
                        )
                        if kind == "bookmark"
                        else post
                    )
                    if body:
                        messages.extend(origins[origin_id][0].messages(body))
                if messages:
                    if (
                        not assets
                        and len(posts) == 1
                        and posts[0][2] == "bookmark"
                        and identity_id == delivery.telegram_chat_id
                    ):
                        # Avoid quoting the same URL and its preview back to the sender.
                        delivery.reply_to_message_id = None
                    for offset, message in enumerate(messages):
                        await self.deliveries.enqueue_telegram_text(
                            session,
                            self.jobs,
                            key=delivery.idempotency_key
                            if not assets and offset == 0
                            else f"post:{delivery.id}:{offset}",
                            user_id=delivery.user_id,
                            chat_id=delivery.chat_id,
                            telegram_chat_id=delivery.telegram_chat_id,
                            reply_to_message_id=delivery.reply_to_message_id,
                            message_thread_id=delivery.message_thread_id,
                            text=message,
                        )
                    if not assets:
                        count += 1
                        continue
            if not assets:
                error_code = await session.scalar(
                    select(DownloadRequestItemRow.error_code)
                    .where(
                        DownloadRequestItemRow.request_id == delivery.download_request_id,
                        DownloadRequestItemRow.error_code.is_not(None),
                    )
                    .order_by(DownloadRequestItemRow.position)
                    .limit(1)
                )
                if (
                    error_code
                    and error_code.startswith("music_")
                    and identity_id == delivery.telegram_chat_id
                ):
                    delivery.reply_to_message_id = None
                job, _ = await self.jobs.enqueue(
                    session,
                    "delivery",
                    JobResourceClass.TELEGRAM,
                    f"delivery:{delivery.id}",
                    {
                        "delivery_id": str(delivery.id),
                        "message_only": "failed",
                        "error_code": error_code
                        or ("video_missing" if note else "no_matching_media"),
                    },
                    priority=20,
                    owner_user_id=delivery.user_id,
                    request_id=delivery.download_request_id,
                )
                await self.repository.set_planned(session, delivery.id, "document")
                await self.repository.set_queued(session, delivery.id, job.id)
                count += 1
                continue
            if note and requested is not None and delivery.telegram_chat_id:
                asset = assets[0][0]
                link = origins[assets[0][2].id][0]
                await self.repository.populate_items(
                    session, delivery.id, [(asset.id, 1, link.caption)]
                )
                await self.deliveries.enqueue_note(
                    session,
                    self.jobs,
                    key=f"delivery:{delivery.id}",
                    user_id=delivery.user_id,
                    chat_id=delivery.chat_id,
                    telegram_chat_id=delivery.telegram_chat_id,
                    reply_to_message_id=delivery.reply_to_message_id,
                    message_thread_id=delivery.message_thread_id,
                    existing_id=delivery.id,
                    request_id=delivery.download_request_id,
                    source={
                        "asset_id": str(asset.id),
                        "start": requested.options.get("start", 0),
                        "duration": requested.options.get("duration", 60),
                    },
                )
                count += 1
                continue

            first_asset = assets[0][0]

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
                for index, (asset, *_rest) in enumerate(assets, 1)
            ]

            captions: dict[UUID, str] = {}
            actions: list[tuple[str, str, UUID, UUID | None]] = []
            for asset, media, origin in assets:
                origin_id = origin.id
                if origin_id in captions:
                    continue
                link, source, album = origins[origin_id]
                info = album or media
                presentation = ResultPresentationBuilder.build(
                    request_id=delivery.download_request_id or delivery.id,
                    source_key=source.adapter_key if source else "web",
                    source_title=link.label,
                    original_url=link.url,
                    canonical_url=info.canonical_url,
                    content_kind="collection" if album else "single",
                    collection_kind=album.kind if album else None,
                    title=info.title,
                    description=info.description,
                    author=info.author_name,
                )
                captions[origin_id], truncated = presentation.build_telegram_html_caption()
                if truncated and presentation.has_description and len(actions) < 10:
                    label = "Описание" if item_count == 1 else f"Описание {len(captions)}"
                    actions.append(("description", label, media.id, asset.id))

            telegram_user_id = identity_id or delivery.telegram_chat_id or 0

            now = datetime.now(UTC)
            token_expires_at = now + timedelta(days=7)
            actions_payload: list[dict[str, str]] = []

            audio_result = next((asset for asset in result_assets if asset.supports_audio), None)
            if audio_result is not None:
                audio_asset, audio_item, *_ = assets[audio_result.position - 1]
                actions.append(("audio", "Аудио", audio_item.id, audio_asset.id))
            videos = [
                (a, i, origins[origin.id][1]) for a, i, origin in assets if a.media_kind == "video"
            ]
            if (
                videos
                and videos[0][2]
                and videos[0][2].adapter_key not in {"instagram", "generic_web"}
                and delivery.telegram_chat_id == telegram_user_id
                and videos[0][1].canonical_url
            ):
                actions.append(("cover", "Обложка", videos[0][1].id, videos[0][0].id))
            for n, (video, item, _) in enumerate(videos[:10], 1):
                actions.append(
                    (
                        "video_note",
                        "Кружочек" if len(videos) == 1 else f"Кружочек {n}",
                        item.id,
                        video.id,
                    )
                )

            for kind, label, item_id, asset_id in actions:
                token = secrets.token_urlsafe(16)
                session.add(
                    TelegramActionTokenRow(
                        id=uuid.uuid4(),
                        token=token,
                        action_kind=kind,
                        user_id=delivery.user_id,
                        telegram_user_id=telegram_user_id,
                        chat_id=delivery.telegram_chat_id or 0,
                        delivery_id=delivery.id,
                        request_id=delivery.download_request_id,
                        media_item_id=item_id,
                        asset_id=asset_id,
                        created_at=now,
                        expires_at=token_expires_at,
                    )
                )
                actions_payload.append({"kind": kind, "token": token, "text": label})

            await self.deliveries.enqueue_assets(
                session,
                self.jobs,
                delivery_id=delivery.id,
                user_id=delivery.user_id,
                items=[
                    (asset.id, index, captions[origin.id])
                    for index, (asset, _, origin) in enumerate(assets, 1)
                ],
                first_kind=first_asset.media_kind,
                request_id=delivery.download_request_id,
                as_document=as_document,
                partial=request_status in {"partially_completed", "failed"},
                actions=actions_payload,
            )
            count += 1
        return count
