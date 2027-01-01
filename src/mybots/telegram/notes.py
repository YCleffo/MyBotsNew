"""Resolve an owned video for one queued video-note delivery."""

from __future__ import annotations

import asyncio
import re
import shutil
from collections.abc import AsyncGenerator, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import UUID

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mybots.db.models.core import TelegramIdentityRow
from mybots.db.models.delivery import DeliveryItemRow, DeliveryRow
from mybots.db.models.media import MediaAssetRow
from mybots.db.models.telegram import TelegramUpdateRow
from mybots.delivery.models import Delivery
from mybots.downloads.handler import DownloadJobHandler
from mybots.downloads.recovery import recover_video
from mybots.media.video_note import MAX_DURATION_SECONDS, VideoNoteEncoder, VideoNoteError
from mybots.storage.service import StorageService
from mybots.telegram.errors import TelegramApiError
from mybots.telegram.gateway import TelegramGateway
from mybots.telegram.models import parse_update

_MAX_INPUT = 512 * 1024 * 1024
_LOCAL_ROOT = Path("/var/lib/telegram-bot-api")
_USAGE = "Пришлите видео с подписью /circle, ответьте на видео или добавьте одну ссылку. Пример отрезка с 15-й секунды на 20 секунд — /circle 15 20."
_ERROR = "Видео недоступно. Пришлите видеофайл до 512 МиБ или ссылку на ролик."


def clip_options(argument: str, urls: list[str]) -> tuple[int, int]:
    words = [w for w in argument.split() if w not in urls]
    if (
        len(words) > 2
        or len(urls) > 1
        or any(not re.fullmatch(r"\d{1,5}(?::[0-5]\d){0,2}", word) for word in words)
    ):
        raise VideoNoteError(_USAGE)
    values: list[int] = []
    for word in words:
        value = 0
        for part in word.split(":"):
            value = 60 * value + int(part)
        values.append(value)
    start = values[0] if values else 0
    duration = values[1] if len(values) > 1 else MAX_DURATION_SECONDS
    if start > 86400 or not 1 <= duration <= MAX_DURATION_SECONDS:
        raise VideoNoteError(
            "Начало должно быть в пределах суток, длительность — от 1 до 60 секунд."
        )
    return start, duration


def attached_video(raw: Mapping[str, Any]) -> str | None:
    reply: dict[str, Any] = raw.get("reply_to_message") or {}
    for message in (raw, reply):
        if message.get("has_protected_content"):
            continue
        for kind in ("video", "video_note", "animation", "document"):
            media: dict[str, Any] = message.get(kind) or {}
            if kind == "document" and not str(media.get("mime_type", "")).startswith("video/"):
                continue
            file_id = media.get("file_id")
            if isinstance(file_id, str) and file_id:
                if int(media.get("file_size") or 0) > _MAX_INPUT:
                    raise VideoNoteError(_ERROR)
                return file_id
    return None


def copy_local_video(source: Path, output: Path, root: Path = _LOCAL_ROOT) -> None:
    copy_local_file(source, output, root, _MAX_INPUT, video_only=True)


def copy_local_file(
    source: Path, output: Path, root: Path, limit: int, *, video_only: bool = False
) -> None:
    categories = {"videos", "video_notes", "animations", "documents"}
    if not video_only:
        categories.update(
            {"music", "audio", "voice", "photos", "voices", "audios", "sounds", "stickers"}
        )
    # The local server returns an absolute path with a sensitive parent directory.
    # Never pass it to ffmpeg, persist it, or include it in an exception.
    try:
        relative = source.relative_to(root)
        if (
            len(relative.parts) != 3
            or relative.parts[1] not in categories
            or source.resolve(strict=True) != source
            or not source.is_file()
            or not 0 < source.stat().st_size <= limit
        ):
            raise VideoNoteError(_ERROR)
        with source.open("rb") as src, output.open("wb") as dest:
            shutil.copyfileobj(src, dest, length=1024 * 1024)
    except (OSError, RuntimeError, ValueError):
        raise VideoNoteError(_ERROR) from None


@asynccontextmanager
async def delivered_video(
    sessions: async_sessionmaker[AsyncSession],
    storage: StorageService,
    gateway: TelegramGateway,
    owner: UUID,
    chat_id: int | None,
    original_id: UUID,
    asset_id: UUID,
    downloads: DownloadJobHandler | None = None,
) -> AsyncGenerator[Path]:
    """Use the original owner's confirmed Telegram send for a later button press."""
    async with sessions() as session:
        row = (
            await session.execute(
                select(
                    MediaAssetRow, DeliveryItemRow.telegram_file_id, DeliveryRow.download_request_id
                )
                .join(DeliveryItemRow, DeliveryItemRow.asset_id == MediaAssetRow.id)
                .join(DeliveryRow, DeliveryRow.id == DeliveryItemRow.delivery_id)
                .where(
                    DeliveryRow.id == original_id,
                    DeliveryRow.user_id == owner,
                    DeliveryRow.telegram_chat_id == chat_id,
                    DeliveryItemRow.status == "sent",
                    MediaAssetRow.id == asset_id,
                    MediaAssetRow.media_kind == "video",
                )
            )
        ).one_or_none()
    if not row:
        raise VideoNoteError(_ERROR)
    asset, file_id, request_id = row
    if not storage.telegram_only and not asset.storage_key.startswith("transient/"):
        path = storage.resolve_path(asset.storage_key)
        if asset.state == "available" and path.is_file():
            yield path
            return

    limit = max(asset.size_bytes or 0, _MAX_INPUT)
    async with AsyncExitStack() as files:
        if file_id:
            staging = storage.temporary_path(".video")
            files.callback(staging.unlink, missing_ok=True)
            try:
                await receive_attachment(gateway, file_id, staging, limit, video_only=True)
                if not staging.stat().st_size:
                    raise VideoNoteError(_ERROR)
            except TelegramApiError as exc:
                if exc.status_code not in {400, 404}:
                    raise
            except (VideoNoteError, FileNotFoundError):
                pass
            else:
                yield staging
                return
            staging.unlink(missing_ok=True)
        if downloads and request_id and chat_id and chat_id > 0:
            try:
                recovered = await recover_video(downloads, files, owner, request_id, asset, limit)
            except Exception as exc:
                structlog.get_logger(__name__).warning(
                    "video_recovery_failed", kind=type(exc).__name__
                )
            else:
                if recovered:
                    yield recovered
                    return
        raise VideoNoteError(
            "Не удалось получить видео из Telegram и по исходной ссылке. Попробуйте позже."
        )


class NoteRenderer:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        storage: StorageService,
        gateway: TelegramGateway,
        encoder: VideoNoteEncoder,
        downloads: DownloadJobHandler | None = None,
    ) -> None:
        self.downloads = downloads
        self.sessions, self.storage, self.gateway, self.encoder = (
            sessions,
            storage,
            gateway,
            encoder,
        )

    async def _asset(self, delivery: Delivery, asset_id: UUID, original_id: UUID) -> Path:
        async with self.sessions() as session:
            key = await session.scalar(
                select(MediaAssetRow.storage_key)
                .join(DeliveryItemRow, DeliveryItemRow.asset_id == MediaAssetRow.id)
                .join(DeliveryRow, DeliveryRow.id == DeliveryItemRow.delivery_id)
                .where(
                    DeliveryRow.id == original_id,
                    DeliveryRow.user_id == delivery.user_id,
                    DeliveryRow.telegram_chat_id == delivery.telegram_chat_id,
                    MediaAssetRow.id == asset_id,
                    MediaAssetRow.media_kind == "video",
                    MediaAssetRow.state == "available",
                )
            )
        if not key:
            raise VideoNoteError(_ERROR)
        return self.storage.resolve_path(key)

    async def _download(self, delivery: Delivery, update_id: int, output: Path) -> None:
        async with self.sessions() as session:
            update = await session.get(TelegramUpdateRow, update_id)
            owner = await session.scalar(
                select(TelegramIdentityRow.telegram_user_id).where(
                    TelegramIdentityRow.user_id == delivery.user_id
                )
            )
            if not update or update.chat_id != delivery.telegram_chat_id:
                raise VideoNoteError(_ERROR)
            message = parse_update(update.raw_payload).message
            if not owner or not message or not message.from_user or message.from_user.id != owner:
                raise VideoNoteError(_ERROR)
            file_id = attached_video(message.raw or {})
        if not file_id:
            raise VideoNoteError(_ERROR)
        await receive_attachment(self.gateway, file_id, output, _MAX_INPUT, video_only=True)

    @asynccontextmanager
    async def render(
        self, delivery: Delivery, payload: Mapping[str, object]
    ) -> AsyncGenerator[Path]:
        output = self.storage.temporary_path(".mp4")
        async with AsyncExitStack() as files:
            files.callback(output.unlink, missing_ok=True)
            if "original_id" in payload:
                source = await files.enter_async_context(
                    delivered_video(
                        self.sessions,
                        self.storage,
                        self.gateway,
                        delivery.user_id,
                        delivery.telegram_chat_id,
                        UUID(str(payload["original_id"])),
                        UUID(str(payload["asset_id"])),
                        self.downloads,
                    )
                )
            elif "asset_id" in payload:
                source = await self._asset(
                    delivery,
                    UUID(str(payload["asset_id"])),
                    delivery.id,
                )
            else:
                staging = self.storage.temporary_path(".video")
                files.callback(staging.unlink, missing_ok=True)
                await self._download(delivery, int(str(payload["update_id"])), staging)
                source = staging
            await self.encoder.encode(
                source,
                output,
                start_seconds=int(str(payload.get("start", 0))),
                duration_seconds=int(str(payload.get("duration", MAX_DURATION_SECONDS))),
            )
            yield output


async def receive_attachment(
    gateway: TelegramGateway, file_id: str, output: Path, limit: int, *, video_only: bool = False
) -> None:
    metadata: dict[str, Any] = await gateway.get_file(file_id)
    path = metadata.get("file_path")
    if not isinstance(path, str) or not path or int(metadata.get("file_size") or 0) > limit:
        raise VideoNoteError(_ERROR)
    if Path(path).is_absolute():
        await asyncio.to_thread(
            copy_local_file, Path(path), output, _LOCAL_ROOT, limit, video_only=video_only
        )
    else:
        total = 0
        with output.open("wb") as stream:
            async for chunk in gateway.download_file(path):
                total += len(chunk)
                if total > limit:
                    raise VideoNoteError(_ERROR)
                stream.write(chunk)
