"""Durable Telegram audio delivery, independent of CPU derivation."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import cast
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mybots.core.errors import PermanentJobError, RetryableJobError
from mybots.db.models.delivery import TelegramFileCacheRow
from mybots.db.models.media import MediaAssetRow, MediaItemRow
from mybots.downloads.handler import DownloadJobHandler
from mybots.jobs.models import JobExecutionContext, JobResult
from mybots.media.ffmpeg import FfmpegError, FfmpegRunner
from mybots.media.probe import LOCAL_FORMATS
from mybots.media.video_note import VideoNoteError
from mybots.storage.service import StorageService
from mybots.telegram.attribution import asset_links
from mybots.telegram.errors import TelegramApiError, TelegramTransportError
from mybots.telegram.gateway import TelegramGateway
from mybots.telegram.notes import delivered_video


class AudioDeliveryJobHandler:
    job_type = "audio_send"

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        gateway: TelegramGateway,
        storage: StorageService,
        ffmpeg_bin: str = "ffmpeg",
        *,
        downloads: DownloadJobHandler | None = None,
    ) -> None:
        self.sessions = session_factory
        self.downloads = downloads
        self.gateway = gateway
        self.storage = storage
        self.ffmpeg = FfmpegRunner(ffmpeg_bin, timeout_seconds=900)

    async def _from_video(
        self, context: JobExecutionContext, chat_id: int, original_id: UUID, asset_id: UUID
    ) -> JobResult:
        owner = context.job.owner_user_id
        if not owner or chat_id <= 0:
            raise PermanentJobError("Missing private delivery", "invalid_audio_delivery")
        async with self.sessions() as db:
            links = await asset_links(db, owner, [asset_id], context.job.request_id)
            item = await db.scalar(
                select(MediaItemRow).join(MediaAssetRow).where(MediaAssetRow.id == asset_id)
            )
        if item is None or asset_id not in links:
            raise PermanentJobError("Missing video source", "source_asset_missing")
        caption = links[asset_id].caption
        output = self.storage.temporary_path(".m4a")
        try:
            async with delivered_video(
                self.sessions,
                self.storage,
                self.gateway,
                owner,
                chat_id,
                original_id,
                asset_id,
                self.downloads,
            ) as video:
                await self.ffmpeg.run(
                    [
                        "-y",
                        "-protocol_whitelist",
                        "file",
                        "-format_whitelist",
                        LOCAL_FORMATS,
                        "-i",
                        str(video),
                        "-vn",
                        "-c:a",
                        "aac",
                        "-b:a",
                        "192k",
                        str(output),
                    ],
                    output=output,
                )
            context.raise_if_cancelled()
            size = output.stat().st_size
            await self.gateway.send_audio(
                chat_id,
                output,
                filename="audio.m4a",
                caption=caption,
                title=item.title,
                performer=item.author_name,
                duration=max(1, (item.duration_ms + 500) // 1000) if item.duration_ms else None,
            )
        except VideoNoteError as exc:
            await self.gateway.send_message(chat_id, f"{exc}\n{caption}")
            raise PermanentJobError("Video unavailable", "source_asset_missing") from None
        except FfmpegError:
            await self.gateway.send_message(chat_id, f"Не удалось извлечь аудио.\n{caption}")
            raise PermanentJobError("Audio extraction failed", "ffmpeg_extraction_failed") from None
        except (TelegramApiError, TelegramTransportError) as exc:
            raise self._telegram_error(exc) from exc
        finally:
            output.unlink(missing_ok=True)
        return JobResult(True, {"source_asset_id": str(asset_id), "files": 1, "size_bytes": size})

    async def execute(
        self, context: JobExecutionContext, payload: Mapping[str, object]
    ) -> JobResult:
        try:
            media_item_id = UUID(str(payload["media_item_id"]))
            chat_id = int(str(payload["chat_id"]))
            quality = str(payload.get("quality_profile", "standard"))
        except (KeyError, TypeError, ValueError) as exc:
            raise PermanentJobError(
                "Invalid audio delivery payload", "invalid_audio_delivery"
            ) from exc

        context.raise_if_cancelled()
        if "original_id" in payload:
            return await self._from_video(
                context, chat_id, UUID(str(payload["original_id"])), UUID(str(payload["asset_id"]))
            )
        if self.storage.telegram_only:
            raise PermanentJobError("Library audio is disabled", "library_unavailable")
        async with self.sessions() as session:
            row = (
                await session.execute(
                    select(MediaAssetRow, MediaItemRow)
                    .join(MediaItemRow, MediaItemRow.id == MediaAssetRow.media_item_id)
                    .where(
                        MediaAssetRow.media_item_id == media_item_id,
                        MediaAssetRow.media_kind == "audio",
                        MediaAssetRow.state == "available",
                    )
                    .order_by((MediaAssetRow.variant_key == f"audio:{quality}").desc())
                    .limit(1)
                )
            ).first()
            if row is None:
                raise RetryableJobError("Audio derivative is not available", "audio_not_ready")
            asset, item = row
            duration_ms = asset.duration_ms or item.duration_ms
            duration = max(1, (duration_ms + 500) // 1000) if duration_ms else None
            title, performer = item.title, item.author_name
            cached = await session.get(TelegramFileCacheRow, asset.id)
            size = asset.size_bytes
            asset_id, storage_key = asset.id, asset.storage_key
            file_id = cached.file_id if cached is not None else None
            caption = None
            if context.job.owner_user_id:
                links = await asset_links(
                    session, context.job.owner_user_id, [asset_id], context.job.request_id
                )
                if asset_id in links:
                    caption = links[asset_id].caption

        response: object | None = None
        if file_id:
            try:
                response = await self.gateway.send_audio_by_file_id(
                    chat_id,
                    file_id,
                    caption=caption,
                    duration=duration,
                    title=title,
                    performer=performer,
                )
            except TelegramApiError as exc:
                if exc.status_code != 400:
                    raise self._telegram_error(exc) from exc
                # Telegram rejected an obsolete cached file ID. Upload the file.

        if response is None:
            path = self.storage.resolve_path(storage_key)
            if not path.is_file():
                raise RetryableJobError("Audio file is missing", "audio_file_missing")
            context.raise_if_cancelled()
            try:
                response = await self.gateway.send_audio(
                    chat_id,
                    path,
                    caption=caption,
                    duration=duration,
                    title=title,
                    performer=performer,
                )
            except (TelegramApiError, TelegramTransportError) as exc:
                raise self._telegram_error(exc) from exc

        actual_file_id = self._file_id(response)
        if actual_file_id:
            async with self.sessions() as session:
                async with session.begin():
                    await session.execute(
                        pg_insert(TelegramFileCacheRow)
                        .values(
                            asset_id=asset_id,
                            file_id=actual_file_id,
                            updated_at=datetime.now(UTC),
                        )
                        .on_conflict_do_update(
                            index_elements=["asset_id"],
                            set_={
                                "file_id": actual_file_id,
                                "updated_at": datetime.now(UTC),
                            },
                        )
                    )
        if context.job.owner_user_id and chat_id > 0:
            async with self.sessions.begin() as session:
                await session.execute(
                    text("""
                    INSERT INTO gallery.entries(id,user_id,asset_id,media_item_id,origin)
                    SELECT gen_random_uuid(),f.user_id,:asset,:media,'audio'
                    FROM gallery.library f JOIN core.telegram_identities t ON t.user_id=f.user_id
                    CROSS JOIN core.bot_policy p
                    WHERE f.user_id=:uid AND t.telegram_user_id=:chat AND f.media_item_id=:media
                    AND NOT f.is_private AND f.deleted_at IS NULL AND p.audio_archive
                    LIMIT 1 ON CONFLICT DO NOTHING
                """),
                    {
                        "asset": asset_id,
                        "media": media_item_id,
                        "uid": context.job.owner_user_id,
                        "chat": chat_id,
                    },
                )
        return JobResult(True, {"asset_id": str(asset_id), "files": 1, "size_bytes": size})

    @staticmethod
    def _file_id(response: object) -> str | None:
        if not isinstance(response, dict):
            return None
        result = cast(Mapping[str, object], response)
        audio = result.get("audio")
        if not isinstance(audio, dict):
            return None
        value = cast(Mapping[str, object], audio).get("file_id")
        return value if isinstance(value, str) and value else None

    @staticmethod
    def _telegram_error(exc: TelegramApiError | TelegramTransportError) -> Exception:
        if isinstance(exc, TelegramApiError) and exc.permanent:
            return PermanentJobError("Telegram rejected audio delivery", "telegram_audio_rejected")
        return RetryableJobError(
            "Telegram audio delivery is temporarily unavailable",
            "telegram_audio_retryable",
            retry_after_seconds=exc.retry_after if isinstance(exc, TelegramApiError) else None,
        )
