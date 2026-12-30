"""Application adapter for Telegram updates; intentionally not an aiogram handler."""

from __future__ import annotations

import html
import re
from datetime import UTC, datetime
from uuid import UUID, uuid4

import structlog
from sqlalchemy import String, cast, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mybots.access.provisioning import UserProvisioningService
from mybots.config import load_settings
from mybots.core.errors import InputSizeLimitError, SourceNotSupportedError, UrlExtractionError
from mybots.core.models import ChatType, TelegramIdentityInput, UserStatus
from mybots.core.text import normalize_text
from mybots.db.models.downloads import DownloadRequestItemRow, DownloadRequestRow
from mybots.db.models.media import MediaAssetRow, MediaCollectionRow, MediaItemRow, MediaOriginRow
from mybots.db.models.telegram import TelegramActionTokenRow, TelegramUpdateRow
from mybots.db.repositories.access import AccessRepositoryImpl
from mybots.db.repositories.delivery import DeliveryRepositoryImpl
from mybots.db.repositories.users import UserRepository
from mybots.delivery.service import DeliveryService
from mybots.downloads.models import DownloadAction
from mybots.downloads.service import DownloadRequestService
from mybots.downloads.url_extractor import extract_urls
from mybots.jobs.service import JobService
from mybots.media.video_note import VideoNoteError
from mybots.telegram.channels import CHANNEL_COMMANDS, channel_command
from mybots.telegram.commands import HELP, parse_command, tagged_action
from mybots.telegram.gallery import gallery_command
from mybots.telegram.gateway import TelegramGateway
from mybots.telegram.models import (
    TelegramCallbackQuery,
    TelegramMessage,
    TelegramUpdate,
    parse_update,
)
from mybots.telegram.notes import attached_video, clip_options
from mybots.telegram.repository import TelegramUpdateRepository
from mybots.telegram.workspace_commands import (
    ADMIN_COMMANDS,
    PAGES,
    handle_admin,
    markup,
    private_only,
)
from mybots.workspace import identity
from mybots.workspace.access import Actor, actor_for, preferences
from mybots.workspace.contracts import Problem, Submit
from mybots.workspace.imports import attached_track, queue_import
from mybots.workspace.requests import Operations, Target, history, search_url, send_audio
from mybots.workspace.runtime import Workspace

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
        workspace: Workspace | None = None,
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
        self._users = users or (workspace.ops.users if workspace else UserRepository())
        self._provision = UserProvisioningService(self._users, AccessRepositoryImpl())
        self._ws = workspace
        self._delivery = delivery_service or DeliveryService(DeliveryRepositoryImpl())

        self._ops = (
            workspace.ops
            if workspace
            else Operations(
                load_settings(), self._downloads, self._jobs, self._delivery, self._users
            )
        )
        self._owner = self._ops.settings.telegram.owner_id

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
                    if user.status != UserStatus.ACTIVE:
                        await self._updates.mark_processed(session, update.update_id)
                        return
                    try:
                        response = await self._dispatch(session, update, message, user.id, chat.id)
                    except (VideoNoteError, Problem) as exc:
                        response = html.escape(str(exc))
                    except (
                        SourceNotSupportedError,
                        UrlExtractionError,
                        InputSizeLimitError,
                    ):
                        response = "Не удалось разобрать ссылку. Отправьте один полный адрес http или https. Список сайтов — /sources."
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
                            reply_markup=markup(message, self._ws),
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
                if tok.user_id:
                    try:
                        actor = await actor_for(s, tok.user_id, self._owner)
                        actor.check()
                    except Problem:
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

        elif action_token.action_kind == "video_note" and token_owner_id and action_token.asset_id:

            async def enqueue_note(s: AsyncSession) -> None:
                owner = await self._users.get_by_id(s, token_owner_id)
                if owner is None or owner.status != UserStatus.ACTIVE:
                    return
                await self._delivery.enqueue_note(
                    s,
                    self._jobs,
                    user_id=token_owner_id,
                    chat_id=None,
                    telegram_chat_id=chat_id,
                    reply_to_message_id=msg_id,
                    message_thread_id=callback_query.message.message_thread_id
                    if callback_query.message
                    else None,
                    key=f"note:callback:{callback_query.id}",
                    source={
                        "asset_id": str(action_token.asset_id),
                        "original_id": str(action_token.delivery_id),
                    },
                )

            if session is not None:
                await enqueue_note(session)
            else:
                async with self._session_factory.begin() as s:
                    await enqueue_note(s)
        elif action_token.action_kind == "cover" and token_owner_id and media_item_id:

            async def cover(db: AsyncSession) -> None:
                url = await db.scalar(
                    select(MediaItemRow.canonical_url).where(MediaItemRow.id == media_item_id)
                )
                if url and url.startswith(("https://", "http://")):
                    actor = await actor_for(db, token_owner_id, self._owner)
                    await self._ops.submit(
                        db,
                        actor,
                        Submit(text=url, key=uuid4(), action=DownloadAction.IMAGE),
                        unmirrored=True,
                    )

            try:
                if session is not None:
                    await cover(session)
                else:
                    async with self._session_factory.begin() as db:
                        await cover(db)
            except (Problem, SourceNotSupportedError, UrlExtractionError):
                await self._gateway.send_message(
                    chat_id, "Обложка сейчас недоступна.", reply_to_message_id=msg_id
                )
        elif action_token.action_kind == "audio" and token_owner_id and media_item_id:

            async def _enqueue_job(s: AsyncSession) -> None:
                await send_audio(
                    s,
                    self._jobs,
                    token_owner_id,
                    chat_id,
                    media_item_id,
                    callback_query.id,
                    action_token.request_id,
                    cached=audio_asset_id is not None,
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
        user, _identity, _created = await self._provision.get_or_create_from_telegram_identity(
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
        text = message.text or ""
        command = parse_command(text)
        actor = await actor_for(session, user_id, self._owner)
        target = Target(
            chat_id,
            message.chat.id,
            update.update_id,
            message.message_id,
            message.message_thread_id,
        )
        ws = self._ws
        if command and command.name == "/start" and command.argument.startswith("i_"):
            private_only(message)
            await identity.consume(session, "invite", command.argument[2:], actor.id)
            return "Доступ открыт.\n\n" + HELP
        actor.check()
        if command:
            name = command.name
            if name in ("/start", "/help"):
                return HELP + (
                    "\n\n/admin — управление ботом"
                    if actor.admin and message.chat.type == "private"
                    else ""
                )
            if name == "/me":
                private_only(message)
                return (
                    f"Ваш ID в MyBots — <code>{user_id}</code>.\nTelegram ID — <code>{actor.telegram_id}</code>."
                    + ("\nВладелец бота." if actor.owner else "")
                )
            if name == "/sources":
                rows = await self._ops.destinations(session)
                lines: list[str] = []
                for row in rows:
                    pause = (
                        f" · пауза до {row.paused_until:%d.%m %H:%M} UTC"
                        if row.paused_until
                        else ""
                    )
                    suffix = " · только ссылки" if row.links_only else ""
                    if row.key == "yandex_music":
                        suffix = " · загрузка треков, альбомов и плейлистов"
                    elif row.key in {"spotify", "soundcloud"}:
                        suffix = " · загрузка треков и плейлистов"
                    lines.append(
                        f"{html.escape(row.name)} — <code>{html.escape(row.key)}</code>{suffix}{pause}"
                    )
                return (
                    "<b>Источники и ключи для /bind</b>\n"
                    + "\n".join(lines)
                    + "\n\nYouTube — ролики, Shorts, записи завершённых эфиров и посты. Доступность зависит от публикации и ограничений сайта."
                )
            if name in CHANNEL_COMMANDS:
                return await channel_command(
                    session, self._gateway, user_id, message, name, command.argument
                )
            if name in ("/gallery", "/get"):
                private_only(message)
                return await gallery_command(
                    session, self._ops, actor, target, name, command.argument
                )
            if name in ADMIN_COMMANDS:
                private_only(message)
                if not ws:
                    return "Управление недоступно."
                return await handle_admin(session, actor, ws, command)
            if name == "/browser":
                private_only(message)
                link = await identity.issue(session, actor, "browser", ws.base if ws else "")
                await self._gateway.send_private_notice(
                    actor.telegram_id,
                    "Ссылка открывает ваши личные файлы. Никому её не отправляйте. Один вход за 5 минут.\n"
                    f'<a href="{html.escape(link.url)}">Войти в MyBots</a>',
                )
                return None
            if name == "/search":
                return await self._submit(
                    session, actor, target, search_url(command.argument), DownloadAction.AUTO
                )
            if name in ("/history", "/status"):
                private_only(message)
                return await self._history(session, actor, name == "/status")
            if name in ("/fileon", "/fileoff", "/circleon", "/circleoff"):
                private_only(message)
                enabled = name.endswith("on")
                circle = name.startswith("/circle")
                await preferences(
                    session,
                    actor,
                    actor.preferences.model_copy(
                        update={"auto_circle" if circle else "as_file": enabled}
                    ),
                )
                if circle:
                    return "Автокружочки включены." if enabled else "Автокружочки выключены."
                return (
                    "Обычные ссылки теперь отправляются файлами."
                    if enabled
                    else "Обычные ссылки снова отправляются как медиа."
                )
            if command.action == DownloadAction.VIDEO_NOTE:
                urls = extract_urls(command.argument)
                start, duration = clip_options(command.argument, urls)
                if urls:
                    return await self._submit(
                        session, actor, target, urls[0], command.action, start, duration
                    )
                if not attached_video(message.raw or {}):
                    return "Ответьте на видео командой /circle или пришлите /circle со ссылкой. Пример отрезка — <code>/circle 0:15 20</code>."
                await self._note(session, actor, target, start, duration)
                return None
            if name == "/cancel":
                if message.chat.type != "private":
                    raise Problem("Отмена доступна в личной переписке с ботом.")
                return await self._cancel(session, actor, command.argument)
            if name in ("/save", "/remux"):
                private_only(message)
                return await queue_import(
                    session, self._jobs, actor, target, message.raw or {}, remux=name == "/remux"
                )
            if command.action is not None:
                if not command.argument:
                    return f"После {name} укажите URL."
                return await self._submit(session, actor, target, command.argument, command.action)
            if name in PAGES:
                private_only(message)
                if not ws or not ws.base:
                    return "Приложение подключается. Повторите через минуту."
                return (
                    "Откройте MyBots по кнопке ниже. Для входа с компьютера используйте /browser."
                )
            return "Неизвестная команда. Используйте /help."
        raw = message.raw or {}
        if message.chat.type == "private" and any(
            raw.get(k)
            for k in ("photo", "audio", "voice", "document", "video", "video_note", "animation")
        ):
            if attached_track(raw, actor.telegram_id):
                await queue_import(session, self._jobs, actor, target, raw)
                return None
            if actor.preferences.auto_circle and attached_video(raw):
                await self._note(session, actor, target, 0, 60)
                return None
            if not extract_urls(text):
                if actor.policy.audio_archive and (raw.get("audio") or raw.get("voice")):
                    return await queue_import(session, self._jobs, actor, target, raw)
                return "Ответьте на вложение командой /save, чтобы сохранить его в медиатеку. Для видео также доступны /circle и /remux."
        urls = extract_urls(text)
        if not urls:
            return "Отправьте ссылку или используйте /help. Для кружочка ответьте на видео командой /circle."
        remaining = text
        for url in urls:
            remaining = remaining.replace(url, " ")
        plain_link = not (message.raw or {}).get("caption") and not remaining.strip(" \t\r\n,;")
        return await self._submit(
            session, actor, target, text, tagged_action(text), plain_link=plain_link
        )

    async def _note(
        self, db: AsyncSession, actor: Actor, target: Target, start: int, duration: int
    ) -> None:
        await self._delivery.enqueue_note(
            db,
            self._jobs,
            user_id=actor.id,
            chat_id=target.chat_id,
            telegram_chat_id=target.telegram_id,
            reply_to_message_id=target.message_id,
            message_thread_id=target.thread_id,
            key=f"note:update:{target.update_id}",
            source={"start": start, "duration": duration, "update_id": target.update_id},
        )

    async def _submit(
        self,
        db: AsyncSession,
        actor: Actor,
        target: Target,
        value: str,
        action: DownloadAction | None,
        start: int = 0,
        duration: int = 60,
        plain_link: bool = False,
    ) -> str | None:
        if len(value) > 4096:
            raise Problem("Разделите сообщение на части до 4096 символов.")
        item = Submit(text=value, action=action, key=uuid4(), start=start, duration=duration)
        result = await self._ops.submit(db, actor, item, target)
        if result.deferred:
            return "Загрузка отложена. Она запустится автоматически после обслуживания."
        if target.telegram_id > 0:
            if plain_link and not actor.preferences.keep_links and target.message_id is not None:
                try:
                    await self._gateway.delete_message(target.telegram_id, target.message_id)
                except Exception as exc:
                    log.warning(
                        "telegram_incoming_delete_failed",
                        chat_id=target.telegram_id,
                        message_id=target.message_id,
                        error=str(exc),
                    )
            try:
                await self._gateway.send_message(
                    target.telegram_id,
                    "Принял ссылку. Начинаю скачивание...",
                    message_thread_id=target.thread_id,
                )
            except Exception as exc:
                log.warning(
                    "telegram_status_send_failed",
                    chat_id=target.telegram_id,
                    error=str(exc),
                )
        return None

    async def _history(self, db: AsyncSession, actor: Actor, active: bool) -> str:
        queue = await history(db, actor, limit=10, active=active)
        if not queue.items:
            return (
                "Активных загрузок нет."
                if active
                else "Загрузок пока нет. Отправьте первую ссылку."
            )
        labels = {
            "queued": "в очереди",
            "running": "обработка",
            "completed": "готово",
            "failed": "ошибка",
            "cancelled": "отменено",
            "partially_completed": "частично",
            "received": "принято",
        }
        lines = ["<b>Активные загрузки</b>" if active else "<b>Последние загрузки · UTC</b>"]
        for item in queue.items:
            key = str(item.id)[-8:]
            status = "отложено" if item.deferred else labels[item.status.value]
            cancellable = item.status.value in {"received", "queued", "running"}
            if item.status.value == "completed":
                if item.delivery in {"pending", "queued", "sending"}:
                    status = "отправляется"
                elif item.delivery == "failed":
                    status = "ошибка отправки"
            suffix = f"/cancel_{key}" if active and cancellable else f"<code>{key}</code>"
            lines.append(
                f"{item.queued_at:%d.%m %H:%M} · {html.escape(item.source)} · {status} · {suffix}"
            )
        return "\n".join(lines)

    async def _cancel(self, session: AsyncSession, actor: Actor, argument: str) -> str:
        if argument and not re.fullmatch(
            r"[A-Fa-f0-9]{8}(?:-[A-Fa-f0-9]{4}-[A-Fa-f0-9]{4}-[A-Fa-f0-9]{4}-[A-Fa-f0-9]{12})?",
            argument,
        ):
            return "Укажите номер из /queue или отправьте /cancel без номера."
        query = select(DownloadRequestRow.id).where(
            DownloadRequestRow.user_id == actor.id,
            DownloadRequestRow.status.in_(["queued", "running", "received"]),
        )
        if argument:
            query = query.where(cast(DownloadRequestRow.id, String).endswith(argument.lower()))
        ids = (
            await session.scalars(
                query.order_by(DownloadRequestRow.created_at.desc()).limit(2 if argument else 1)
            )
        ).all()
        if not ids:
            return "Нет активной загрузки для отмены."
        if len(ids) != 1:
            return "Номер совпал у нескольких загрузок. Отмену не выполнял."
        return (await self._ops.cancel(session, actor, ids[0])).message
