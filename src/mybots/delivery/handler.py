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
from mybots.delivery.service import DeliveryService
from mybots.jobs.models import JobExecutionContext, JobResult
from mybots.jobs.service import JobService
from mybots.storage.service import StorageService
from mybots.telegram.delivery import (
    TelegramDeliveryAsset,
    TelegramDeliveryPlanner,
    TelegramPlanningError,
)
from mybots.telegram.errors import TelegramApiError, TelegramTransportError
from mybots.telegram.gateway import TelegramGateway

_FAILURE_MESSAGES = {
    "source_access_auth_required": "Для этой публикации нужен вход в аккаунт источника.",
    "source_access_auth_expired": "Сессия источника истекла. Нужен повторный вход.",
    "source_access_private_or_restricted": "Публикация закрыта или доступ к ней ограничен.",
    "source_access_not_found": "Публикация удалена, устарела или недоступна.",
    "source_access_rate_limited": "Источник ограничил число запросов. Попробуйте позже.",
    "source_access_challenge_required": "Источник требует проверки аккаунта.",
    "source_access_network": "Источник временно недоступен. Попробуйте позже.",
    "source_audio_unavailable": "В публикации нет доступной аудиодорожки.",
}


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
        jobs: JobService,
    ) -> None:
        self.jobs = jobs
        self.deliveries = DeliveryService(repository)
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
        text = payload.get("text")
        if payload.get("message_only") == "failed":
            text = _FAILURE_MESSAGES.get(
                str(payload.get("error_code")), "Не удалось загрузить содержимое ссылки."
            )
        if isinstance(text, str):
            async with self.sessions.begin() as session:
                if not await self.repository.begin_text_send(session, delivery_id):
                    raise self._ambiguous_send()
            try:
                text_response: object = await self.gateway.send_message(
                    chat_id,
                    text,
                    reply_to_message_id=delivery.reply_to_message_id,
                    message_thread_id=delivery.message_thread_id,
                    reply_markup=cast(dict[str, object] | None, payload.get("reply_markup")),
                )
            except (TelegramApiError, TelegramTransportError) as exc:
                await self._raise_telegram_error(delivery_id, exc)
            message_id = self._message_id(text_response)
            async with self.sessions.begin() as session:
                await self.repository.mark_sent(
                    session, delivery_id, telegram_message_id=message_id
                )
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
            by_id = {str(asset.id): (di, asset, item) for di, asset, item in pending}
            for batch in plan.batches:
                selected = [by_id[a.asset_id] for a in batch.assets]
                paths = [
                    self.storage.resolve_path(asset.storage_key) for _di, asset, _item in selected
                ]
                if not all(path.is_file() for path in paths):
                    raise PermanentJobError("Available asset file is missing", "asset_file_missing")
                context.raise_if_cancelled()
                is_anchor = selected[0][0].position == rows[0][0].position
                reply = delivery.reply_to_message_id if is_anchor else None
                reply_markup = _extract_actions_markup(payload) if is_anchor else None
                asset_ids = [di.asset_id for di, _, _ in selected]
                async with self.sessions.begin() as session:
                    if not await self.repository.begin_media_send(session, delivery_id, asset_ids):
                        raise self._ambiguous_send()

                try:
                    if batch.method == "media_group":
                        media = [
                            {
                                "type": "photo" if asset.media_kind == "image" else "video",
                                "media": f"attach://file{i}",
                                **(
                                    {"caption": di.caption, "parse_mode": "HTML"}
                                    if i == 0 and di.caption
                                    else {}
                                ),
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
                        responses = [response]
                except (TelegramApiError, TelegramTransportError) as exc:
                    if not isinstance(exc, TelegramTransportError) or not exc.outcome_unknown:
                        async with self.sessions.begin() as session:
                            await self.repository.reset_media_send(session, delivery_id, asset_ids)
                    await self._raise_telegram_error(delivery_id, exc)

                if len(responses) != len(asset_ids):
                    raise self._ambiguous_send()
                for response in responses:
                    self._message_id(response)
                async with self.sessions.begin() as session:
                    for asset_id, response in zip(asset_ids, responses, strict=True):
                        await self.repository.mark_item_sent(
                            session, delivery_id, asset_id, response
                        )
                    if batch.method == "media_group" and reply_markup:
                        await self.deliveries.enqueue_telegram_text(
                            session,
                            self.jobs,
                            key=f"telegram_album_actions:{delivery_id}",
                            user_id=delivery.user_id,
                            chat_id=delivery.chat_id,
                            telegram_chat_id=chat_id,
                            reply_to_message_id=self._message_id(responses[0]),
                            message_thread_id=delivery.message_thread_id,
                            text="Действия с результатом",
                            reply_markup=reply_markup,
                            queue_name=context.job.queue_name,
                        )
            async with self.sessions.begin() as session:
                if payload.get("partial"):
                    await self.deliveries.enqueue_telegram_text(
                        session,
                        self.jobs,
                        key=f"telegram_partial:{delivery_id}",
                        user_id=delivery.user_id,
                        chat_id=delivery.chat_id,
                        telegram_chat_id=chat_id,
                        reply_to_message_id=None,
                        message_thread_id=delivery.message_thread_id,
                        text="Часть файлов загрузить не удалось.",
                        queue_name=context.job.queue_name,
                    )
                await self.repository.mark_sent(session, delivery_id)
            return JobResult(True, {"delivery_id": str(delivery_id)})
        except TelegramPlanningError as exc:
            raise PermanentJobError(str(exc), exc.code) from exc

    @staticmethod
    def _ambiguous_send() -> PermanentJobError:
        return PermanentJobError(
            "Telegram send could not be confirmed. Review the target before retrying.",
            "telegram_send_ambiguous",
        )

    @classmethod
    def _message_id(cls, response: object) -> int:
        if isinstance(response, dict):
            message_id = cast(dict[str, object], response).get("message_id")
            if type(message_id) is int:
                return message_id
        raise cls._ambiguous_send()

    async def _transient_error(self, delivery_id: UUID, code: str, message: str) -> None:
        async with self.sessions() as session:
            async with session.begin():
                await self.repository.record_transient_error(session, delivery_id, code, message)

    async def _raise_telegram_error(
        self, delivery_id: UUID, exc: TelegramApiError | TelegramTransportError
    ) -> NoReturn:
        if isinstance(exc, TelegramTransportError) and exc.outcome_unknown:
            raise self._ambiguous_send() from None
        await self._transient_error(delivery_id, exc.code, str(exc))
        if isinstance(exc, TelegramTransportError):
            raise RetryableJobError(str(exc), "telegram_transport") from exc
        if exc.retryable:
            raise RetryableJobError(str(exc), "telegram_retryable", exc.retry_after) from exc
        raise PermanentJobError(str(exc), "telegram_permanent") from exc
