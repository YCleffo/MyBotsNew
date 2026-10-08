"""Application adapter for Telegram updates; intentionally not an aiogram handler."""

from __future__ import annotations

from uuid import UUID

import structlog
from sqlalchemy import String, cast, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mybots.core.models import ChatType, TelegramIdentityInput
from mybots.db.models.downloads import DownloadRequestRow
from mybots.db.repositories.delivery import DeliveryRepositoryImpl
from mybots.db.repositories.users import UserRepository
from mybots.delivery.service import DeliveryService
from mybots.downloads.models import DownloadAction, DownloadRequestCreateInput
from mybots.downloads.service import DownloadRequestService
from mybots.downloads.url_extractor import extract_urls
from mybots.telegram.commands import parse_command
from mybots.telegram.gateway import TelegramGateway
from mybots.telegram.models import TelegramMessage, TelegramUpdate
from mybots.telegram.repository import TelegramUpdateRepository

log = structlog.get_logger(__name__)


class TelegramUpdateRouter:
    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        gateway: TelegramGateway,
        download_service: DownloadRequestService,
        bot_key: str = "default",
        updates: TelegramUpdateRepository | None = None,
        users: UserRepository | None = None,
        delivery_service: DeliveryService | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._gateway = gateway
        self._downloads = download_service
        self._bot_key = bot_key
        self._updates = updates or TelegramUpdateRepository()
        self._users = users or UserRepository()
        self._delivery = delivery_service or DeliveryService(DeliveryRepositoryImpl())

    async def initial_offset(self) -> int | None:
        async with self._session_factory() as session:
            last = await self._updates.offset(session, self._bot_key)
            return last + 1 if last is not None else None

    async def handle(self, update: TelegramUpdate) -> None:
        message = update.message
        # Durably accept any update first; unsupported ones are then safe to ignore.
        async with self._session_factory() as session:
            async with session.begin():
                inserted = await self._updates.accept(session, self._bot_key, update)
                if not inserted:
                    return
                if message is None or message.from_user is None:
                    await self._updates.mark_processed(session, update.update_id)
                    return
                user, chat = await self._resolve_identity(session, message)
                response = await self._dispatch(session, update, message, user.id, chat.id)
                await self._updates.mark_processed(session, update.update_id)
        if response is not None:
            try:
                await self._gateway.send_message(
                    message.chat.id,
                    response,
                    reply_to_message_id=message.message_id,
                    message_thread_id=message.message_thread_id,
                )
            except Exception as exc:
                log.warning(
                    "telegram_ack_failed",
                    update_id=update.update_id,
                    error=type(exc).__name__,
                )

    async def _resolve_identity(self, session: AsyncSession, message: TelegramMessage):
        assert message.from_user is not None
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
    ) -> str:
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
        return "Ссылка принята, загружаю…"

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
