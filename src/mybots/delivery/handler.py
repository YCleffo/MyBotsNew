from __future__ import annotations

from collections.abc import Mapping
from typing import NoReturn, cast
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mybots.core.errors import PermanentJobError, RetryableJobError
from mybots.db.models.delivery import DeliveryItemRow
from mybots.db.models.media import MediaAssetRow, MediaItemRow
from mybots.db.repositories.delivery import DeliveryRepositoryImpl
from mybots.jobs.models import JobExecutionContext, JobResult
from mybots.storage.service import StorageService
from mybots.telegram.delivery import (
    TelegramDeliveryAsset,
    TelegramDeliveryPlanner,
    TelegramPlanningError,
)
from mybots.telegram.errors import TelegramApiError, TelegramTransportError
from mybots.telegram.gateway import TelegramGateway


def _extract_actions_markup(payload: Mapping[str, object]) -> dict[str, object] | None:
    raw = payload.get("actions")
    if not isinstance(raw, list):
        return None
    raw_list = cast(list[object], raw)
    buttons: list[dict[str, str]] = []
    for elem in raw_list:
        if isinstance(elem, dict):
            elem_map = cast(dict[str, object], elem)
            token = elem_map.get("token")
            text = elem_map.get("text")
            if token is not None:
                token_str = str(token)
                text_str = str(text) if text is not None else ""
                buttons.append({"text": text_str, "callback_data": f"act:{token_str}"})
    if buttons:
        return {"inline_keyboard": [buttons]}
    return None


class DeliveryJobHandler:
    job_type = "delivery"

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        repository: DeliveryRepositoryImpl,
        gateway: TelegramGateway,
        storage: StorageService,
        planner: TelegramDeliveryPlanner,
    ) -> None:
        self.sessions, self.repository, self.gateway, self.storage, self.planner = (
            sessions,
            repository,
            gateway,
            storage,
            planner,
        )

    async def execute(
        self, context: JobExecutionContext, payload: Mapping[str, object]
    ) -> JobResult:
        delivery_id = UUID(str(payload["delivery_id"]))
        context.raise_if_cancelled()
        async with self.sessions() as session:
            async with session.begin():
                delivery = await self.repository.get_delivery(session, delivery_id)
                if delivery is None:
                    raise PermanentJobError("Delivery not found", "delivery_not_found")
                if delivery.status.value == "sent":
                    return JobResult(True, {"delivery_id": str(delivery_id)})
                if delivery.status.value == "cancelled":
                    return JobResult(True, {"cancelled": True})
                await self.repository.mark_sending(session, delivery_id)
                chat_id = delivery.telegram_chat_id
        if chat_id is None:
            raise PermanentJobError("Telegram chat is missing", "delivery_target_missing")
        if payload.get("message_only") == "failed":
            try:
                await self.gateway.send_message(
                    chat_id,
                    "Не удалось загрузить содержимое ссылки.",
                    reply_to_message_id=delivery.reply_to_message_id,
                    message_thread_id=delivery.message_thread_id,
                )
            except (TelegramApiError, TelegramTransportError) as exc:
                await self._raise_telegram_error(delivery_id, exc)
            async with self.sessions() as session:
                async with session.begin():
                    await self.repository.mark_sent(session, delivery_id)
            return JobResult(True, {"delivery_id": str(delivery_id)})
        async with self.sessions() as session:
            rows = (
                await session.execute(
                    select(DeliveryItemRow, MediaAssetRow, MediaItemRow)
                    .join(MediaAssetRow, MediaAssetRow.id == DeliveryItemRow.asset_id)
                    .join(MediaItemRow, MediaItemRow.id == MediaAssetRow.media_item_id)
                    .where(DeliveryItemRow.delivery_id == delivery_id)
                    .order_by(DeliveryItemRow.position)
                )
            ).all()
        pending = [(di, asset, item) for di, asset, item in rows if di.status != "sent"]
        plan_assets = [
            TelegramDeliveryAsset(
                str(asset.id),
                index,
                asset.media_kind,
                asset.mime_type,
                asset.filename,
                asset.size_bytes,
                (asset.duration_ms // 1000) if asset.duration_ms else None,
                item.title,
                item.author_name,
            )
            for index, (_di, asset, item) in enumerate(pending, 1)
        ]
        try:
            plan = self.planner.plan(plan_assets)
            first = True
            by_id = {str(asset.id): (di, asset, item) for di, asset, item in pending}
            for batch in plan.batches:
                selected = [by_id[a.asset_id] for a in batch.assets]
                paths = [
                    self.storage.resolve_path(asset.storage_key) for _di, asset, _item in selected
                ]
                if not all(path.is_file() for path in paths):
                    raise PermanentJobError("Available asset file is missing", "asset_file_missing")
                reply = delivery.reply_to_message_id if first else None
                first = False
                reply_markup = _extract_actions_markup(payload)

                if batch.method == "media_group":
                    media = [
                        {
                            "type": "photo" if asset.media_kind == "image" else "video",
                            "media": f"attach://file{i}",
                            **({"caption": di.caption} if i == 0 and di.caption else {}),
                        }
                        for i, (di, asset, _item) in enumerate(selected)
                    ]
                    responses = await self.gateway.send_media_group(
                        chat_id,
                        media,
                        paths,
                        reply_to_message_id=reply,
                        message_thread_id=delivery.message_thread_id,
                    )
                    for (di, _asset, _item), response in zip(selected, responses, strict=True):
                        await self._sent(delivery_id, di.asset_id, response)
                    if reply_markup is not None:
                        await self.gateway.send_message(
                            chat_id,
                            "Действия с результатом:",
                            reply_markup=reply_markup,
                            message_thread_id=delivery.message_thread_id,
                        )
                else:
                    di, _asset, media_item = selected[0]
                    kwargs: dict[str, object] = {
                        "caption": di.caption,
                        "reply_to_message_id": reply,
                        "message_thread_id": delivery.message_thread_id,
                    }
                    if reply_markup is not None:
                        kwargs["reply_markup"] = reply_markup
                    if batch.method == "audio":
                        kwargs["duration"] = batch.assets[0].duration_seconds
                        kwargs["title"] = media_item.title
                        kwargs["performer"] = media_item.author_name
                    method = getattr(self.gateway, f"send_{batch.method}")
                    response: dict[str, object] = await method(chat_id, paths[0], **kwargs)
                    await self._sent(delivery_id, di.asset_id, response)
            if payload.get("partial"):
                await self.gateway.send_message(
                    chat_id,
                    "Часть файлов загрузить не удалось.",
                    message_thread_id=delivery.message_thread_id,
                )
            async with self.sessions() as session:
                async with session.begin():
                    await self.repository.mark_sent(session, delivery_id)
            return JobResult(True, {"delivery_id": str(delivery_id)})
        except TelegramApiError as exc:
            await self._raise_telegram_error(delivery_id, exc)
        except TelegramTransportError as exc:
            await self._raise_telegram_error(delivery_id, exc)
        except TelegramPlanningError as exc:
            raise PermanentJobError(str(exc), exc.code) from exc

    async def _sent(self, delivery_id: UUID, asset_id: UUID, response: dict[str, object]) -> None:
        async with self.sessions() as session:
            async with session.begin():
                await self.repository.mark_item_sent(session, delivery_id, asset_id, response)

    async def _transient_error(self, delivery_id: UUID, code: str, message: str) -> None:
        async with self.sessions() as session:
            async with session.begin():
                await self.repository.record_transient_error(session, delivery_id, code, message)

    async def _raise_telegram_error(
        self, delivery_id: UUID, exc: TelegramApiError | TelegramTransportError
    ) -> NoReturn:
        await self._transient_error(delivery_id, exc.code, str(exc))
        if isinstance(exc, TelegramTransportError):
            raise RetryableJobError(str(exc), "telegram_transport") from exc
        if exc.retryable:
            raise RetryableJobError(str(exc), "telegram_retryable", exc.retry_after) from exc
        raise PermanentJobError(str(exc), "telegram_permanent") from exc
