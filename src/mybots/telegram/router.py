"""Application adapter for Telegram updates; intentionally not an aiogram handler."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import structlog
from sqlalchemy import String, cast, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mybots.core.models import ChatType, TelegramIdentityInput
from mybots.core.text import normalize_text
from mybots.db.models.downloads import DownloadRequestItemRow, DownloadRequestRow
from mybots.db.models.media import MediaAssetRow, MediaCollectionRow, MediaItemRow, MediaOriginRow
from mybots.db.models.telegram import TelegramActionTokenRow, TelegramUpdateRow
from mybots.db.repositories.delivery import DeliveryRepositoryImpl
from mybots.db.repositories.users import UserRepository
from mybots.delivery.service import DeliveryService
from mybots.downloads.models import DownloadAction, DownloadRequestCreateInput
from mybots.downloads.service import DownloadRequestService
from mybots.downloads.url_extractor import extract_urls
from mybots.jobs.models import JobResourceClass
from mybots.jobs.service import JobService
from mybots.telegram.commands import parse_command
from mybots.telegram.gateway import TelegramGateway
from mybots.telegram.models import (
    TelegramCallbackQuery,
    TelegramMessage,
    TelegramUpdate,
    parse_update,
)
from mybots.telegram.repository import TelegramUpdateRepository

log = structlog.get_logger(__name__)


class TelegramUpdateRouter:
    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        gateway: TelegramGateway,
        download_service: DownloadRequestService,
        job_service: JobService,
        bot_key: str = "default",
        updates: TelegramUpdateRepository | None = None,
        users: UserRepository | None = None,
        delivery_service: DeliveryService | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._gateway = gateway
        self._downloads = download_service
        self._jobs = job_service
        self._bot_key = bot_key
        self._updates = updates or TelegramUpdateRepository()
        self._users = users or UserRepository()
        self._delivery = delivery_service or DeliveryService(DeliveryRepositoryImpl())

    async def initial_offset(self) -> int | None:
        async with self._session_factory() as session:
            last = await self._updates.offset(session, self._bot_key)
            return last + 1 if last is not None else None

    async def handle(self, update: TelegramUpdate) -> None:
        # Compatibility entrypoint for callers processing an update directly.
        async with self._session_factory() as session:
            async with session.begin():
                await self._updates.accept(session, self._bot_key, update)
        await self.process_persisted(update.update_id)

    async def process_persisted(self, update_id: int) -> None:
        callback_info: tuple[TelegramUpdate, TelegramCallbackQuery] | None = None
        async with self._session_factory() as session:
            async with session.begin():
                row = await session.get(TelegramUpdateRow, update_id, with_for_update=True)
                if row is None:
                    raise ValueError(f"Telegram update {update_id} is not in the inbox")
                if row.status == "processed":
                    return
                update = parse_update(row.raw_payload)

                if update.callback_query is not None:
                    callback_info = (update, update.callback_query)
                else:
                    message = update.message
                    if message is None or message.from_user is None:
                        await self._updates.mark_processed(session, update.update_id)
                        return
                    user, chat = await self._resolve_identity(session, message)
                    response = await self._dispatch(session, update, message, user.id, chat.id)
                    if response is not None:
                        await self._delivery.enqueue_telegram_text(
                            session,
                            self._jobs,
                            key=f"telegram_response:{self._bot_key}:{update_id}",
                            user_id=user.id,
                            chat_id=chat.id,
                            telegram_chat_id=message.chat.id,
                            reply_to_message_id=message.message_id,
                            message_thread_id=message.message_thread_id,
                            text=response,
                        )
                    await self._updates.mark_processed(session, update.update_id)

        if callback_info is not None:
            cb_update, cb_query = callback_info
            await self.handle_callback_query(None, cb_update, cb_query)
            # Do not acknowledge durable completion until the callback action
            # has finished. A failed Telegram call must remain retryable.
            async with self._session_factory() as session:
                async with session.begin():
                    await self._updates.mark_processed(session, update_id)

    async def handle_callback_query(
        self,
        session: AsyncSession | None,
        update: TelegramUpdate,
        callback_query: TelegramCallbackQuery,
    ) -> None:
        try:
            await self._gateway.answer_callback_query(callback_query.id)
        except Exception as exc:
            log.warning("callback_answer_failed", query_id=callback_query.id, error=str(exc))

        data = callback_query.data or ""
        chat_id = (
            callback_query.message.chat.id
            if callback_query.message
            else callback_query.from_user.id
        )
        msg_id = callback_query.message.message_id if callback_query.message else None

        if not data.startswith("act:"):
            return

        token = data.removeprefix("act:")
        now = datetime.now(UTC)

        async def _query_data() -> tuple[
            TelegramActionTokenRow | None, str | None, UUID | None, UUID | None, int, UUID | None
        ]:
            async def _run(s: AsyncSession):
                tok = (
                    await s.execute(
                        select(TelegramActionTokenRow).where(
                            TelegramActionTokenRow.token == token,
                            TelegramActionTokenRow.expires_at > now,
                        )
                    )
                ).scalar_one_or_none()
                if tok is None:
                    return None, None, None, None, 0, None
                desc = None
                if tok.action_kind == "description" and tok.media_item_id is not None:
                    if tok.request_id is not None:
                        desc = await s.scalar(
                            select(MediaCollectionRow.description)
                            .join(
                                DownloadRequestItemRow,
                                DownloadRequestItemRow.id == MediaCollectionRow.request_item_id,
                            )
                            .join(
                                MediaOriginRow,
                                MediaOriginRow.request_item_id == DownloadRequestItemRow.id,
                            )
                            .where(
                                DownloadRequestItemRow.request_id == tok.request_id,
                                MediaOriginRow.media_item_id == tok.media_item_id,
                            )
                            .order_by(
                                DownloadRequestItemRow.position, MediaOriginRow.resolved_position
                            )
                            .limit(1)
                        )
                    if desc is None:
                        item = await s.get(MediaItemRow, tok.media_item_id)
                        desc = item.description if item else None
                audio_asset_id = None
                if tok.action_kind == "audio" and tok.media_item_id is not None:
                    audio_asset = (
                        (
                            await s.execute(
                                select(MediaAssetRow).where(
                                    MediaAssetRow.media_item_id == tok.media_item_id,
                                    MediaAssetRow.media_kind == "audio",
                                    MediaAssetRow.state == "available",
                                )
                            )
                        )
                        .scalars()
                        .first()
                    )
                    if audio_asset is not None:
                        audio_asset_id = audio_asset.id
                return (
                    tok,
                    desc,
                    audio_asset_id,
                    tok.media_item_id,
                    tok.telegram_user_id,
                    tok.user_id,
                )

            if session is not None:
                return await _run(session)
            async with self._session_factory() as s:
                return await _run(s)

        (
            action_token,
            description,
            audio_asset_id,
            media_item_id,
            token_user_id,
            token_owner_id,
        ) = await _query_data()

        if action_token is None:
            await self._gateway.send_message(
                chat_id,
                "Это действие устарело или не существует.",
                reply_to_message_id=msg_id,
            )
            return

        # Ownership check
        if token_user_id != callback_query.from_user.id or action_token.chat_id != chat_id:
            await self._gateway.send_message(
                chat_id,
                "Действие доступно только пользователю, запросившему файл.",
                reply_to_message_id=msg_id,
            )
            return

        if action_token.action_kind == "description":
            if not description or not description.strip():
                await self._gateway.send_message(
                    chat_id, "Описание отсутствует.", reply_to_message_id=msg_id
                )
                return

            clean_desc = normalize_text(description)
            chunks = [clean_desc[i : i + 4000] for i in range(0, len(clean_desc), 4000)]
            for chunk in chunks:
                await self._gateway.send_message(
                    chat_id, chunk, reply_to_message_id=msg_id, parse_mode=None
                )

        elif action_token.action_kind == "audio":
            dedupe_key = f"audio:{media_item_id}:standard"

            async def _enqueue_job(s: AsyncSession) -> None:
                dependencies: list[UUID] = []
                if audio_asset_id is None:
                    derivation, _ = await self._jobs.enqueue(
                        s,
                        "audio_derivation",
                        JobResourceClass.CPU,
                        f"derive:{callback_query.id}",
                        {
                            "media_item_id": str(media_item_id),
                            "quality_profile": "standard",
                        },
                        dedupe_key=dedupe_key,
                        priority=40,
                        owner_user_id=token_owner_id,
                        request_id=action_token.request_id,
                    )
                    dependencies.append(derivation.id)
                await self._jobs.enqueue(
                    s,
                    "audio_send",
                    JobResourceClass.TELEGRAM,
                    f"audio_send:{callback_query.id}",
                    {
                        "media_item_id": str(media_item_id),
                        "chat_id": chat_id,
                        "quality_profile": "standard",
                    },
                    dedupe_key=f"audio_send:{media_item_id}:{chat_id}:standard",
                    priority=20,
                    owner_user_id=token_owner_id,
                    request_id=action_token.request_id,
                    depends_on_job_ids=dependencies,
                )

            if session is not None:
                await _enqueue_job(session)
            else:
                async with self._session_factory() as s:
                    async with s.begin():
                        await _enqueue_job(s)

            await self._gateway.send_message(
                chat_id, "Извлечение аудио запущено...", reply_to_message_id=msg_id
            )

    async def _resolve_identity(self, session: AsyncSession, message: TelegramMessage):
        if message.from_user is None:
            raise ValueError("Message sender is required")
        sender = message.from_user
        user, _identity, _created = await self._users.get_or_create_from_telegram_identity(
            session,
            TelegramIdentityInput(
                telegram_user_id=sender.id,
                username=sender.username,
                first_name=sender.first_name,
                last_name=sender.last_name,
                language_code=sender.language_code,
                is_bot=sender.is_bot,
            ),
        )
        try:
            chat_type = ChatType(message.chat.type)
        except ValueError:
            chat_type = ChatType.PRIVATE
        chat = await self._users.upsert_telegram_chat(
            session, message.chat.id, chat_type, message.chat.title, message.chat.username
        )
        return user, chat

    async def _dispatch(
        self,
        session: AsyncSession,
        update: TelegramUpdate,
        message: TelegramMessage,
        user_id: UUID,
        chat_id: UUID,
    ) -> str | None:
        text = message.text
        if not text:
            return "Отправьте ссылку на файл или страницу."
        command = parse_command(text)
        if command is not None:
            if command.name == "/start":
                return "Пришлите ссылку — я скачаю доступные медиа и отправлю их сюда."
            if command.name == "/help":
                return "URL, /image URL, /video URL, /audio URL, /all URL, /status, /cancel"
            if command.name == "/status":
                return await self._status(session, user_id)
            if command.name == "/cancel":
                return await self._cancel(session, user_id, command.argument)
            if command.action is not None:
                if not command.argument:
                    return f"После {command.name} укажите URL."
                return await self._create_request(
                    session, update, message, user_id, chat_id, command.argument, command.action
                )
            return "Неизвестная команда. Используйте /help."
        if not extract_urls(text):
            return "Отправьте ссылку или используйте /help."
        return await self._create_request(
            session, update, message, user_id, chat_id, text, DownloadAction.AUTO
        )

    async def _create_request(
        self,
        session: AsyncSession,
        update: TelegramUpdate,
        message: TelegramMessage,
        user_id: UUID,
        chat_id: UUID,
        raw_input: str,
        action: DownloadAction,
    ) -> None:
        aggregate = await self._downloads.create_request(
            session,
            DownloadRequestCreateInput(
                user_id=user_id,
                chat_id=chat_id,
                telegram_update_id=update.update_id,
                telegram_message_id=message.message_id,
                origin_kind="telegram_bot",
                origin_request_key=f"telegram:{update.update_id}",
                correlation_id=f"tg_{update.update_id}",
                raw_input=raw_input,
                requested_action=action,
            ),
        )
        await self._delivery.create_telegram_intent(
            session,
            user_id=user_id,
            chat_id=chat_id,
            telegram_chat_id=message.chat.id,
            reply_to_message_id=message.message_id,
            message_thread_id=message.message_thread_id,
            download_request_id=aggregate.request.id,
        )
        await self._jobs.enqueue(
            session,
            "telegram_cleanup",
            JobResourceClass.TELEGRAM,
            f"telegram_cleanup:{message.chat.id}:{message.message_id}",
            {"chat_id": message.chat.id, "message_id": message.message_id},
            priority=10,
            max_attempts=3,
        )

    async def _status(self, session: AsyncSession, user_id: UUID) -> str:
        rows = (
            (
                await session.execute(
                    select(DownloadRequestRow)
                    .where(DownloadRequestRow.user_id == user_id)
                    .where(DownloadRequestRow.status.in_(["queued", "running"]))
                    .order_by(DownloadRequestRow.created_at.desc())
                    .limit(5)
                )
            )
            .scalars()
            .all()
        )
        if not rows:
            return "Активных загрузок нет."
        return "Активные загрузки: " + ", ".join(
            f"{str(row.id)[:8]} ({row.status})" for row in rows
        )

    async def _cancel(self, session: AsyncSession, user_id: UUID, argument: str) -> str:
        query = (
            select(DownloadRequestRow)
            .where(DownloadRequestRow.user_id == user_id)
            .where(DownloadRequestRow.status.in_(["queued", "running"]))
        )
        if argument:
            query = query.where(cast(DownloadRequestRow.id, String).like(f"{argument}%"))
        row = (
            await session.execute(query.order_by(DownloadRequestRow.created_at.desc()).limit(1))
        ).scalar_one_or_none()
        if row is None:
            return "Нет активной загрузки для отмены."
        await self._downloads.cancel_request(session, row.id)
        return "Загрузка отменена."
