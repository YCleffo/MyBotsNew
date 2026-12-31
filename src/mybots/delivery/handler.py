from __future__ import annotations

from collections.abc import Mapping
from contextlib import AsyncExitStack
from pathlib import Path
from typing import NoReturn, cast
from uuid import UUID

from sqlalchemy import select
from sqlalchemy import text as sql_text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mybots.activity import public_source
from mybots.config import load_settings
from mybots.core.errors import PermanentJobError, RetryableJobError
from mybots.core.types import JSONObject
from mybots.db.models.delivery import DeliveryItemRow
from mybots.db.models.media import MediaAssetRow, MediaItemRow
from mybots.db.models.telegram import TelegramUpdateRow
from mybots.db.repositories.delivery import DeliveryRepositoryImpl
from mybots.delivery.models import Delivery, DeliveryTargetKind
from mybots.delivery.service import DeliveryService
from mybots.jobs.models import JobExecutionContext, JobResult
from mybots.jobs.service import JobService
from mybots.media.video_note import VideoNoteEncoder, VideoNoteError
from mybots.sources.songs import SongCatalog, song_answer, song_query
from mybots.storage.http import SafeHttpClient
from mybots.storage.service import StorageService
from mybots.storage.transient import release_transient
from mybots.telegram.attribution import asset_links, failure_text
from mybots.telegram.channels import enqueue_copies, index_links, still_bound
from mybots.telegram.commands import parse_command
from mybots.telegram.delivery import (
    TelegramDeliveryAsset,
    TelegramDeliveryPlanner,
    TelegramPlanningError,
)
from mybots.telegram.errors import TelegramApiError, TelegramTransportError
from mybots.telegram.gateway import TelegramGateway
from mybots.telegram.guides import requested_guide
from mybots.telegram.models import parse_update
from mybots.telegram.notes import NoteRenderer
from mybots.telegram.reports import requested_report
from mybots.telegram.song import own_audio
from mybots.workspace.assets import display_name
from mybots.workspace.failures import FAILURE_MESSAGES
from mybots.workspace.library import index_delivery


def _delivery_mime_type(asset: MediaAssetRow) -> str | None:
    if asset.media_kind == "image" and asset.container in {"jpeg", "png", "webp"}:
        return f"image/{asset.container}"
    # CDNs may only report binary data. Older converted files lost the type at ffprobe.
    if not asset.mime_type or asset.mime_type == "application/octet-stream":
        if (
            asset.media_kind == "video"
            and asset.container in {"mov", "mp4"}
            and (
                asset.video_codec == "h264" or asset.variant_key.startswith("instagram_video_file")
            )
        ):
            return "video/mp4"
        if asset.media_kind == "audio" and asset.container == "mp3" and asset.audio_codec == "mp3":
            return "audio/mpeg"
    return asset.mime_type


def _upload_filename(asset: MediaAssetRow, position: int) -> str:
    # Instagram slides share the same extensionless basename in separate directories.
    if asset.variant_key.startswith("instagram_"):
        return display_name(
            f"instagram_{position:02d}", asset.variant_key, _delivery_mime_type(asset)
        )
    name = Path(asset.storage_key).name
    return asset.filename if name == "original" else name


def _video_fields(asset: MediaAssetRow) -> dict[str, int]:
    # Desktop shows an unloaded video as 00:00 and 320x320 without these fields.
    fields: dict[str, int] = {}
    if asset.width and asset.height and min(asset.width, asset.height) > 0:
        fields.update(width=asset.width, height=asset.height)
    if asset.duration_ms and asset.duration_ms > 0:
        fields["duration"] = max(1, (asset.duration_ms + 500) // 1000)
    return fields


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
        return {"inline_keyboard": [buttons[i : i + 2] for i in range(0, len(buttons), 2)]}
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
        *,
        encoder: VideoNoteEncoder | None = None,
        catalog: SongCatalog | None = None,
    ) -> None:
        self.jobs = jobs
        self.catalog = catalog or SongCatalog(SafeHttpClient())
        self.notes = NoteRenderer(sessions, storage, gateway, encoder or VideoNoteEncoder())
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
        if self.storage.telegram_only and delivery.target_kind != DeliveryTargetKind.MIRROR:
            if chat_id <= 0 or payload.get("library_track"):
                raise PermanentJobError(
                    "Delivery disabled in Telegram-only mode", "delivery_disabled"
                )
        text = payload.get("text")
        if payload.get("message_only") == "failed":
            async with self.sessions() as session:
                text = await failure_text(
                    session,
                    delivery.download_request_id,
                    FAILURE_MESSAGES.get(
                        str(payload.get("error_code")), "Не удалось загрузить содержимое ссылки."
                    ),
                )
        if (
            isinstance(text, str)
            or payload.get("video_note")
            or delivery.target_kind == DeliveryTargetKind.MIRROR
        ):
            return await self._send_single(
                context, delivery, chat_id, payload, text if isinstance(text, str) else None
            )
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
            if payload.get("library_track") and not await session.scalar(
                sql_text("""SELECT 1 FROM gallery.library f JOIN core.telegram_identities t
                    ON t.user_id=f.user_id WHERE f.asset_id=:aid AND f.user_id=:uid
                    AND t.telegram_user_id=:chat AND NOT f.is_private AND f.deleted_at IS NULL
                    AND f.media_kind='audio' AND f.origin='import'"""),
                {
                    "aid": rows[0][1].id if len(rows) == 1 else None,
                    "uid": delivery.user_id,
                    "chat": chat_id,
                },
            ):
                raise PermanentJobError("Linked recording unavailable", "library_unavailable")
        pending = [(di, asset, item) for di, asset, item in rows if di.status != "sent"]
        plan_assets = [
            TelegramDeliveryAsset(
                str(asset.id),
                index,
                "document" if payload.get("as_document") else asset.media_kind,
                _delivery_mime_type(asset),
                _upload_filename(asset, di.position),
                asset.size_bytes,
                (asset.duration_ms // 1000) if asset.duration_ms else None,
                item.title,
                item.author_name,
            )
            for index, (di, asset, item) in enumerate(pending, 1)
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
                        # Telegram shows a shared caption when only the first
                        # element has one. Keep different sources on their own files.
                        seen: set[str] = set()
                        media: list[dict[str, object]] = []
                        for i, (di, asset, _item) in enumerate(selected):
                            kind = batch.assets[i].media_kind
                            entry: dict[str, object] = {
                                "type": "photo" if kind == "image" else kind,
                                "media": f"attach://file{i}",
                            }
                            if kind == "video":
                                entry.update(_video_fields(asset))
                            elif kind == "document":
                                entry["disable_content_type_detection"] = True
                            if di.caption and di.caption not in seen:
                                entry.update(caption=di.caption, parse_mode="HTML")
                                seen.add(di.caption)
                            media.append(entry)
                        responses = await self.gateway.send_media_group(
                            chat_id,
                            media,
                            paths,
                            filenames=[a.filename for a in batch.assets],
                            reply_to_message_id=reply,
                            message_thread_id=delivery.message_thread_id,
                        )
                    else:
                        di, asset, media_item = selected[0]
                        kwargs: dict[str, object] = {
                            "caption": di.caption,
                            "filename": batch.assets[0].filename,
                            "reply_to_message_id": reply,
                            "message_thread_id": delivery.message_thread_id,
                        }
                        if reply_markup is not None:
                            kwargs["reply_markup"] = reply_markup
                        if batch.method == "video":
                            kwargs.update(_video_fields(asset))
                        elif batch.method == "audio":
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
                        text=await failure_text(
                            session,
                            delivery.download_request_id,
                            "Часть файлов загрузить не удалось.",
                            partial=True,
                        ),
                        queue_name=context.job.queue_name,
                    )
                await self.repository.mark_sent(session, delivery_id)
                save = not self.storage.telegram_only and not any(
                    asset.storage_key.startswith("transient/") for _, asset, _ in rows
                )
                if save:
                    await index_delivery(session, delivery_id)
                await index_links(session, delivery, self.jobs, self.repository, save=save)
                await enqueue_copies(session, delivery, self.jobs, self.repository)
            if not save and delivery.download_request_id:
                await release_transient(self.sessions, self.storage, delivery.download_request_id)
            return JobResult(
                True,
                {
                    "delivery_id": str(delivery_id),
                    "files": len(rows),
                    **(
                        {"public_url": public_source(rows[0][2].canonical_url)}
                        if payload.get("library_track") and len(rows) == 1
                        else {}
                    ),
                    "size_bytes": sum(a.size_bytes or 0 for _, a, _ in rows),
                },
            )
        except TelegramPlanningError as exc:
            raise PermanentJobError(str(exc), exc.code) from exc

    async def _send_single(
        self,
        context: JobExecutionContext,
        delivery: Delivery,
        chat_id: int,
        payload: Mapping[str, object],
        text: str | None,
    ) -> JobResult:
        # Encode and check channel permissions before persisting the send boundary.
        path: Path | None = None
        note_url: str | None = None
        guide = payload.get("guide")
        report = None
        if isinstance(report_id := payload.get("report_update"), int):
            if delivery.target_kind != DeliveryTargetKind.TELEGRAM:
                raise PermanentJobError("Report target unavailable", "delivery_disabled")
            async with self.sessions() as db:
                report = await requested_report(
                    db, report_id, chat_id, delivery.user_id, load_settings().telegram.owner_id
                )
        outcome: JSONObject = {"delivery_id": str(delivery.id)}
        audio: str | None = None
        if isinstance(update_id := payload.get("song_update"), int):
            async with self.sessions() as db:
                update = await db.get_one(TelegramUpdateRow, update_id)
                msg = parse_update(update.raw_payload).message
            if (
                not msg
                or not msg.from_user
                or msg.from_user.id != chat_id
                or msg.chat.id != chat_id
                or msg.chat.type != "private"
                or not (cmd := parse_command(msg.text or ""))
                or cmd.name != "/song"
            ):
                raise PermanentJobError("Invalid song request", "delivery_disabled")
            query = song_query(cmd.argument)
            matches = await self.catalog.search(query)
            text = song_answer(query, matches)
            supplied = own_audio(msg.raw or {}, chat_id)
            if supplied and matches and matches[0].rank(set(query.split())) == 100:
                audio = supplied
                text = matches[0].caption
                outcome["public_url"] = public_source(matches[0].url)
            elif matches:
                text += "\n\nЧтобы получить своё аудио с источником, ответьте на него командой /song с названием и исполнителем."
        manual: Path | None = None
        if guide is not None:
            async with self.sessions() as db:
                manual, text = await requested_guide(db, delivery, chat_id, guide)
        ids: list[int] = []
        sender = 0
        async with AsyncExitStack() as stack:
            try:
                if delivery.target_kind == DeliveryTargetKind.MIRROR:
                    sender = int(str(payload["from_chat"]))
                    ids = cast(list[int], payload["message_ids"])
                    rule = UUID(str(payload["rule"]))
                    async with self.sessions() as session:
                        active = await still_bound(session, delivery, rule)
                    if not active or not await self.gateway.posting_channel(chat_id, sender):
                        async with self.sessions.begin() as session:
                            await self.repository.mark_cancelled(session, delivery.id)
                        return JobResult(True, {"cancelled": True})
                elif payload.get("video_note"):
                    if payload.get("asset_id"):
                        aid = UUID(str(payload["asset_id"]))
                        async with self.sessions() as session:
                            links = await asset_links(
                                session,
                                delivery.user_id,
                                [aid],
                                delivery.download_request_id or context.job.request_id,
                            )
                        if aid in links:
                            note_url = links[aid].url
                    path = await stack.enter_async_context(self.notes.render(delivery, payload))
                    outcome.update(files=1, size_bytes=path.stat().st_size)
            except VideoNoteError as exc:
                text = str(exc)
                if delivery.download_request_id:
                    async with self.sessions() as session:
                        text = await failure_text(session, delivery.download_request_id, text)
            except (TelegramApiError, TelegramTransportError) as exc:
                if isinstance(exc, TelegramTransportError) or exc.retryable:
                    raise RetryableJobError(
                        "Telegram lookup failed",
                        "telegram_lookup",
                        getattr(exc, "retry_after", None),
                    ) from None
                if delivery.target_kind == DeliveryTargetKind.MIRROR:
                    raise PermanentJobError(
                        "Channel permission unavailable", "mirror_forbidden"
                    ) from None
                text = "Не удалось получить видео. Пришлите другой файл."
            context.raise_if_cancelled()
            async with self.sessions.begin() as session:
                if delivery.target_kind == DeliveryTargetKind.MIRROR and not await still_bound(
                    session, delivery, UUID(str(payload["rule"]))
                ):
                    await self.repository.mark_cancelled(session, delivery.id)
                    return JobResult(True, {"cancelled": True})
                if not await self.repository.begin_text_send(session, delivery.id):
                    raise self._ambiguous_send()
            try:
                response: object
                if delivery.target_kind == DeliveryTargetKind.MIRROR and not payload.get("card"):
                    copies = await self.gateway.copy_messages(chat_id, sender, ids)
                    if not copies or len(copies) != len(ids):
                        raise self._ambiguous_send()
                    for result in copies:
                        self._message_id(result)
                    response = copies[0]
                    outcome["files"] = len(copies)
                elif report is not None:
                    response = await self.gateway.send_private_report(
                        chat_id, report.message, report.filename, report.content
                    )
                elif manual is not None:
                    response = await self.gateway.send_document(chat_id, manual, caption=text)
                elif audio:
                    response = await self.gateway.send_audio_by_file_id(
                        chat_id, audio, caption=text
                    )
                elif path is not None:
                    response = await self.gateway.send_video_note(
                        chat_id,
                        path,
                        source_url=note_url,
                        reply_to_message_id=delivery.reply_to_message_id,
                        message_thread_id=delivery.message_thread_id,
                    )
                else:
                    response = await self.gateway.send_message(
                        chat_id,
                        text or "Не удалось обработать запрос.",
                        reply_to_message_id=delivery.reply_to_message_id,
                        message_thread_id=delivery.message_thread_id,
                        reply_markup=cast(dict[str, object] | None, payload.get("reply_markup")),
                    )
            except (TelegramApiError, TelegramTransportError) as exc:
                await self._raise_telegram_error(delivery.id, exc)
            if payload.get("video_note") and path is None:
                outcome["activity_error"] = "video_note_invalid"
            if audio:
                outcome["files"] = 1
                outcome["size_bytes"] = self._audio_size(response)
            async with self.sessions.begin() as session:
                message_id = self._message_id(response)
                for item in delivery.items:
                    if path is not None:
                        await self.repository.mark_item_sent(
                            session, delivery.id, item.asset_id, cast(dict[str, object], response)
                        )
                    else:
                        await self.repository.mark_item_failed(
                            session,
                            delivery.id,
                            item.asset_id,
                            "video_note_invalid",
                            "Video note unavailable",
                        )
                await self.repository.mark_sent(
                    session, delivery.id, telegram_message_id=message_id
                )
                if text and report is None and not payload.get("message_only"):
                    await index_links(
                        session,
                        delivery,
                        self.jobs,
                        self.repository,
                        save=not self.storage.telegram_only,
                    )
        if self.storage.telegram_only and delivery.download_request_id:
            await release_transient(self.sessions, self.storage, delivery.download_request_id)
        return JobResult(True, outcome)

    @staticmethod
    def _audio_size(response: object) -> int | None:
        if not isinstance(response, dict):
            return None
        audio = cast(Mapping[str, object], response).get("audio")
        if not isinstance(audio, dict):
            return None
        size = cast(Mapping[str, object], audio).get("file_size")
        return size if isinstance(size, int) else None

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
