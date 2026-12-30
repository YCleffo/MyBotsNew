"""Restart-safe imports and editing in the existing scheduler."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Literal
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.core.errors import CancelledJobError, PermanentJobError, RetryableJobError
from mybots.jobs.models import JobExecutionContext, JobResourceClass, JobResult
from mybots.media.ffmpeg import FfmpegError
from mybots.media.video_note import VideoNoteError
from mybots.telegram.errors import TelegramApiError, TelegramTransportError
from mybots.telegram.notes import receive_attachment
from mybots.workspace import assets, editor
from mybots.workspace.access import Actor, actor_for, user_lock
from mybots.workspace.contracts import Enqueued, Problem, Render, Result, SendFiles
from mybots.workspace.imports import resolve_attachment
from mybots.workspace.library import selected
from mybots.workspace.runtime import Workspace


async def enqueue_edit(
    db: AsyncSession, ws: Workspace, actor: Actor, aid: UUID, edit: Render, *, send: bool = False
) -> Enqueued:
    await user_lock(db, actor.id)
    file = (await selected(db, actor, [aid]))[0]
    editor.validate_render(edit, file.kind, file.duration, file.audio)
    if await db.scalar(
        text("""SELECT count(*)>=6 FROM jobs.jobs WHERE owner_user_id=:uid
        AND type='media_edit' AND status IN ('running','pending','leased','retry_wait')"""),
        {"uid": actor.id},
    ):
        raise Problem("Дождитесь завершения предыдущих обработок.", 429)
    job, _ = await ws.ops.jobs.enqueue(
        db,
        "media_edit",
        ws.ops.delivery.video_resource
        if edit.kind in ("video", "video_note")
        else JobResourceClass.CPU,
        f"edit:{actor.id}:{edit.key}",
        {"asset_id": str(aid), "edit": edit.model_dump(mode="json"), "send": send},
        owner_user_id=actor.id,
        concurrency_key=f"editor:{actor.id}",
        max_attempts=2,
        timeout_seconds=1900,
    )
    return Enqueued(id=job.id)


async def cancel_edit(db: AsyncSession, ws: Workspace, actor: Actor, jid: UUID) -> Result:
    if not await db.scalar(
        text("""SELECT id FROM jobs.jobs WHERE id=:jid AND owner_user_id=:uid
         AND type IN ('media_edit','telegram_import') AND status IN ('running','leased','pending','retry_wait')"""),
        {"uid": actor.id, "jid": jid},
    ):
        raise Problem("Задача уже завершена.", 409)
    await ws.ops.jobs.cancel_job(db, jid)
    return Result(message="Обработка остановлена")


class MediaWorker:
    def __init__(self, ws: Workspace, kind: Literal["telegram_import", "media_edit"]) -> None:
        self.ws = ws
        self.job_type = kind

    async def execute(
        self, context: JobExecutionContext, payload: Mapping[str, object]
    ) -> JobResult:
        uid = context.job.owner_user_id
        if not uid:
            raise PermanentJobError("No owner for media job", "invalid_payload")
        try:
            return await self._process(context, payload, uid)
        except TelegramTransportError as exc:
            raise RetryableJobError("Telegram attachment unavailable", "telegram_import") from exc
        except (Problem, VideoNoteError, FfmpegError, TelegramApiError) as exc:
            if isinstance(exc, TelegramApiError) and exc.retryable:
                raise RetryableJobError(
                    "Telegram attachment unavailable", "telegram_import", exc.retry_after
                ) from None
            if self.job_type == "telegram_import" or payload.get("send"):
                async with self.ws.sessions.begin() as db:
                    try:
                        actor = await actor_for(db, uid, self.ws.ops.settings.telegram.owner_id)
                        if actor.available:
                            await self._notice(
                                db,
                                actor,
                                context.job.id,
                                "Не удалось сохранить вложение. Проверьте размер и формат файла."
                                if self.job_type == "telegram_import"
                                else "Перепаковка невозможна. В редакторе выберите экспорт видео в MP4.",
                            )
                    except Problem:
                        pass
            raise PermanentJobError("Media processing failed", "media_processing") from None

    async def _notice(self, db: AsyncSession, actor: Actor, jid: UUID, message: str) -> None:
        await self.ws.ops.delivery.enqueue_telegram_text(
            db,
            self.ws.ops.jobs,
            key=f"import-result:{jid}",
            user_id=actor.id,
            chat_id=None,
            telegram_chat_id=actor.telegram_id,
            reply_to_message_id=None,
            message_thread_id=None,
            text=message,
        )

    async def _process(
        self, context: JobExecutionContext, payload: Mapping[str, object], uid: UUID
    ) -> JobResult:
        ws = self.ws
        job_id = context.job.id
        settings = ws.ops.settings
        edit = Render.model_validate(payload["edit"]) if self.job_type == "media_edit" else None
        source_id = UUID(str(payload["asset_id"])) if edit else None
        attachment = None
        source: Path | None = None
        folder: UUID | None = None
        has_audio = False
        name = "file"
        async with ws.sessions.begin() as db:
            actor = await actor_for(db, uid, settings.telegram.owner_id)
            actor.check()
            done = await db.scalar(
                text(
                    "SELECT asset_id FROM gallery.entries WHERE user_id=:uid AND media_item_id=:mid"
                ),
                {"uid": uid, "mid": job_id},
            )
            if done:
                return JobResult(True, {"asset_id": str(done)})
            if source_id and edit:
                file = (await selected(db, actor, [source_id]))[0]
                storage = await db.scalar(
                    text(
                        "SELECT storage_key FROM gallery.library WHERE user_id=:uid AND asset_id=:aid"
                    ),
                    {"uid": uid, "aid": source_id},
                )
                if not storage:
                    raise Problem("Файл недоступен.")
                source = ws.storage.resolve_path(storage)
                has_audio = file.audio
                folder = file.folder
                name = (edit.title or f"{Path(file.title).stem[:150]} · копия") + editor.EXTENSION[
                    edit.kind
                ]
            else:
                attachment = await resolve_attachment(db, actor, int(str(payload["update_id"])))
                await assets.quota(db, ws, actor, max(1, attachment.size))
                name = attachment.name
        context.raise_if_cancelled()
        stage = ws.storage.temporary_path(editor.EXTENSION[edit.kind] if edit else ".upload")
        try:
            if edit and source:
                await editor.render(
                    source,
                    stage,
                    edit,
                    has_audio,
                    settings.webapp.upload_max_bytes,
                    settings.media.ffmpeg_bin,
                    settings.media.ffprobe_bin,
                    video=ws.video,
                )
            elif attachment:
                await receive_attachment(
                    ws.gateway, attachment.file_id, stage, settings.webapp.upload_max_bytes
                )
            else:
                raise Problem("Вложение недоступно.")
            context.raise_if_cancelled()
            inspected = await assets.inspect_file(ws, stage)
            if edit and inspected.kind == "document":
                raise Problem("Не удалось проверить результат обработки.")
            async with ws.sessions.begin() as db:
                await user_lock(db, uid)
                if not await db.scalar(
                    text("""SELECT 1 FROM jobs.jobs WHERE id=:jid
                     AND status='running' AND lease_token=:token AND cancel_requested_at IS NULL
                     AND lease_until>clock_timestamp()"""),
                    {"jid": job_id, "token": context.lease_token},
                ):
                    raise CancelledJobError()
                actor = await actor_for(db, uid, settings.telegram.owner_id)
                if source_id:
                    file = (await selected(db, actor, [source_id]))[0]
                    folder = file.folder
                aid = await assets.publish(
                    db,
                    ws,
                    actor,
                    stage,
                    name,
                    "edit" if edit else "import",
                    source_job=job_id,
                    inspected=inspected,
                    folder=folder,
                )
                if attachment and attachment.track and inspected.kind == "audio":
                    track = attachment.track
                    await db.execute(
                        text("""UPDATE media.media_items SET canonical_url=:url,
                            metadata=metadata || jsonb_build_object('library_track',CAST(:key AS text))
                            WHERE id=:mid"""),
                        {"url": track.url, "key": track.key, "mid": job_id},
                    )
                    await ws.ops.send(
                        db, actor, SendFiles(key=job_id, ids=[aid]), caption=track.caption()
                    )
                elif payload.get("remux") and inspected.kind == "video":
                    await enqueue_edit(
                        db, ws, actor, aid, Render(key=job_id, kind="remux"), send=True
                    )
                elif payload.get("send"):
                    await ws.ops.send(db, actor, SendFiles(key=job_id, ids=[aid]))
                elif not edit:
                    await self._notice(
                        db,
                        actor,
                        job_id,
                        "Файл сохранён. Открыть /gallery или получить /get_" + aid.hex[-12:],
                    )
                context.raise_if_cancelled()
            return JobResult(True, {"asset_id": str(aid)})
        finally:
            stage.unlink(missing_ok=True)
