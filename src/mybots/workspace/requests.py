"""Both transports submit, retry, inspect and cancel the same durable operations."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlencode
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.config import AppSettings
from mybots.core.models import ChatType
from mybots.core.types import JSONObject
from mybots.db.repositories.users import UserRepository
from mybots.delivery.service import DeliveryService
from mybots.downloads.models import DownloadAction, DownloadRequestCreateInput
from mybots.downloads.quality import VideoQuality
from mybots.downloads.service import DownloadRequestService
from mybots.downloads.url_extractor import extract_urls
from mybots.jobs.models import JobResourceClass
from mybots.jobs.service import JobService
from mybots.sources.bookmarks import track_link
from mybots.sources.youtube.search import canonical_search, search_hits
from mybots.storage.http import SafeHttpClient
from mybots.telegram.attribution import asset_links
from mybots.workspace.access import Actor, user_lock
from mybots.workspace.admin import read_policy
from mybots.workspace.contracts import (
    Destination,
    EditorTask,
    Enqueued,
    Problem,
    Queue,
    QueueItem,
    Result,
    SearchResult,
    SendFiles,
    Submit,
)
from mybots.workspace.failures import FAILURE_MESSAGES
from mybots.workspace.library import linked_recording, selected


@dataclass(frozen=True, slots=True)
class Target:
    chat_id: UUID
    telegram_id: int
    update_id: int | None = None
    message_id: int | None = None
    thread_id: int | None = None
    remove_input: bool = False

    @property
    def reply_id(self) -> int | None:
        return None if self.remove_input else self.message_id


def search_url(term: str) -> str:
    try:
        return canonical_search(urlencode({"search_query": " ".join(term.split())}))[2]
    except ValueError as exc:
        raise Problem("Введите поисковый запрос до 150 символов.") from exc


async def search(http: SafeHttpClient, term: str) -> list[SearchResult]:
    return [
        SearchResult(title=title, url=url)
        for title, url in await search_hits(http, search_url(term))
    ]


@dataclass(slots=True)
class Operations:
    settings: AppSettings
    downloads: DownloadRequestService
    jobs: JobService
    delivery: DeliveryService
    users: UserRepository

    async def destinations(self, db: AsyncSession) -> list[Destination]:
        rows = (
            await db.execute(
                text("""
            SELECT s.adapter_key AS key,s.title AS name,c.cooldown_until AS paused_until,
                s.adapter_key NOT IN ('yandex_music','spotify','soundcloud') AND coalesce(s.capabilities->>'links_only'='true',false) AS links_only
            FROM sources.sources s LEFT JOIN sources.access_cooldowns c ON c.source_key=s.adapter_key
              AND c.cooldown_until>now() WHERE s.enabled ORDER BY s.sort_order,s.adapter_key
        """)
            )
        ).mappings()
        return [
            Destination.model_validate(row)
            for row in rows
            if row["key"] in self.downloads.source_keys
        ]

    async def private(self, db: AsyncSession, actor: Actor) -> Target:
        chat = await self.users.upsert_telegram_chat(db, actor.telegram_id, ChatType.PRIVATE)
        return Target(chat_id=chat.id, telegram_id=actor.telegram_id)

    async def submit(
        self,
        db: AsyncSession,
        actor: Actor,
        item: Submit,
        target: Target | None = None,
        *,
        unmirrored: bool = False,
        quality: VideoQuality = VideoQuality.MEDIUM,
    ) -> Enqueued:
        actor.check()
        await user_lock(db, actor.id)
        policy = await read_policy(db, lock=True)
        if policy.approval_required and not actor.approved:
            raise Problem("Требуется одобрение.", 403)
        maximum = self.settings.downloads.max_items_per_request
        urls = extract_urls(item.text, maximum + 1)
        if not urls:
            raise Problem("Укажите полную ссылку http или https.")
        if len(urls) > maximum:
            raise Problem(f"За раз можно отправить до {maximum} ссылок.")
        action = item.action or (
            DownloadAction.DOCUMENT if actor.preferences.as_file else DownloadAction.AUTO
        )
        options: JSONObject = {}
        if action == DownloadAction.VIDEO_NOTE:
            if len(urls) != 1:
                raise Problem("Для кружочка выберите одну ссылку.")
            options = {"start": item.start, "duration": item.duration}
        if action not in (DownloadAction.AUDIO, DownloadAction.IMAGE, DownloadAction.METADATA_ONLY):
            options["video_quality"] = quality.value
        if (
            not self.settings.runtime.telegram_only
            and len(urls) == 1
            and (not target or target.telegram_id == actor.telegram_id)
            and action
            in (
                DownloadAction.AUTO,
                DownloadAction.AUDIO,
                DownloadAction.DOCUMENT,
                DownloadAction.ALL,
            )
            and (track := track_link(urls[0]))
            and track.service == "yandex_music"
            and await linked_recording(db, actor.id, track.key)
        ):
            options["personal_track"] = True
            options["skip_mirror"] = True
        if unmirrored:
            options["skip_mirror"] = True
        origin = f"{actor.id}:{item.key}"
        if target and target.update_id is not None:
            origin = f"telegram:{target.update_id}"
        previous = (
            await db.execute(
                text("""
            SELECT r.id,d.request_id IS NOT NULL AS deferred FROM downloads.requests r
            LEFT JOIN downloads.deferred d ON d.request_id=r.id
            WHERE r.origin_request_key=:key AND r.user_id=:uid
        """),
                {"key": origin, "uid": actor.id},
            )
        ).first()
        if previous:
            return Enqueued(id=previous.id, deferred=previous.deferred)
        count = await db.scalar(
            text("""SELECT count(*) FROM downloads.requests WHERE user_id=:uid
            AND status IN ('received','queued','running')"""),
            {"uid": actor.id},
        )
        if not actor.owner and count and count >= self.settings.webapp.max_open_requests:
            raise Problem("Очередь заполнена. Дождитесь завершения загрузки или отмените её.", 429)
        destination = target or await self.private(db, actor)
        agg = await self.downloads.create_request(
            db,
            DownloadRequestCreateInput(
                user_id=actor.id,
                chat_id=destination.chat_id,
                telegram_update_id=destination.update_id,
                telegram_message_id=destination.message_id,
                origin_kind="telegram_bot" if target else "miniapp",
                origin_request_key=origin,
                correlation_id=f"tg_{destination.update_id}" if target else f"web_{item.key}",
                raw_input=item.text,
                requested_action=action,
                options=options,
            ),
        )
        rid = agg.request.id
        await self.delivery.create_telegram_intent(
            db,
            user_id=actor.id,
            chat_id=destination.chat_id,
            telegram_chat_id=destination.telegram_id,
            reply_to_message_id=destination.reply_id,
            message_thread_id=destination.thread_id,
            download_request_id=rid,
        )
        deferred = policy.maintenance and not actor.owner
        if deferred:
            await db.execute(
                text("""
                INSERT INTO downloads.deferred(request_id) VALUES(:rid) ON CONFLICT DO NOTHING
            """),
                {"rid": rid},
            )
            await db.execute(
                text("""UPDATE jobs.jobs SET available_at='infinity'
                WHERE request_id=:rid AND status='pending' AND type='download'"""),
                {"rid": rid},
            )
        return Enqueued(id=rid, deferred=deferred)

    async def retry(self, db: AsyncSession, actor: Actor, rid: UUID, key: UUID) -> Enqueued:
        row = (
            await db.execute(
                text("""
            SELECT r.raw_input,i.action,i.options FROM downloads.requests r
            JOIN downloads.request_items i ON i.request_id=r.id AND i.position=1
            WHERE r.user_id=:uid AND r.id=:rid AND r.status IN ('cancelled','failed','completed','partially_completed')
        """),
                {"uid": actor.id, "rid": rid},
            )
        ).first()
        if not row or not row.raw_input:
            raise Problem("Запрос недоступен или уже выполняется.", 409)
        if await db.scalar(
            text("""SELECT 1 FROM delivery.deliveries WHERE download_request_id=:rid
            AND user_id=:uid AND target_kind='telegram' AND status IN ('pending','queued','sending')"""),
            {"rid": rid, "uid": actor.id},
        ):
            raise Problem("Дождитесь завершения отправки в Telegram.", 409)
        return await self.submit(
            db,
            actor,
            Submit(
                text=row.raw_input,
                action=row.action,
                key=key,
                start=row.options.get("start", 0),
                duration=row.options.get("duration", 60),
            ),
            unmirrored=True,
            quality=VideoQuality.stored(row.options.get("video_quality")),
        )

    async def cancel(self, db: AsyncSession, actor: Actor, rid: UUID) -> Result:
        await user_lock(db, actor.id)
        active = await db.scalar(
            text("""SELECT id FROM downloads.requests WHERE user_id=:uid
            AND id=:rid AND status IN ('received','queued','running')"""),
            {"uid": actor.id, "rid": rid},
        )
        if not active:
            raise Problem("Загрузка уже завершена или недоступна.", 409)
        await self.downloads.cancel_request(db, rid)
        await db.execute(text("DELETE FROM downloads.deferred WHERE request_id=:rid"), {"rid": rid})
        return Result(message="Загрузка отменена.")

    async def send(
        self,
        db: AsyncSession,
        actor: Actor,
        item: SendFiles,
        target: Target | None = None,
        *,
        caption: str | None = None,
    ) -> Enqueued:
        actor.check()
        await user_lock(db, actor.id)
        files = await selected(db, actor, item.ids)
        destination = target or await self.private(db, actor)
        if actor.telegram_id != destination.telegram_id:
            raise Problem("Доступно в личном чате.", 403)
        key = f"gallery:{target.update_id}" if target else f"send:{actor.id}:{item.key}"
        if item.kind in ("audio", "video_note"):
            if len(files) != 1 or files[0].kind != "video":
                raise Problem("Выберите одно видео.")
            if item.kind == "audio":
                if not files[0].audio:
                    raise Problem("В видео нет звуковой дорожки.")
                media_id = await db.scalar(
                    text("SELECT media_item_id FROM media.assets WHERE id=:id"), {"id": files[0].id}
                )
                if not media_id:
                    raise Problem("Видео не найдено.")
                jid = await send_audio(
                    db, self.jobs, actor.id, destination.telegram_id, media_id, key
                )
                return Enqueued(id=jid)
        intent = await self.delivery.repository.create_intent(
            db,
            user_id=actor.id,
            chat_id=destination.chat_id,
            telegram_chat_id=destination.telegram_id,
            reply_to_message_id=destination.reply_id,
            message_thread_id=destination.thread_id,
            idempotency_key=key,
        )
        if intent.job_id:
            return Enqueued(id=intent.id)
        links = await asset_links(db, actor.id, [file.id for file in files])
        assets: list[tuple[UUID, int, str | None]] = []
        for pos, file in enumerate(files, 1):
            label = caption if pos == 1 else None
            if not label and file.id in links:
                label = links[file.id].caption
            if not label and file.url and (track := track_link(file.url)):
                label = track.caption()
            assets.append((file.id, pos, label))
        if item.kind == "video_note":
            await self.delivery.repository.populate_items(db, intent.id, assets)
            await self.delivery.enqueue_note(
                db,
                self.jobs,
                user_id=actor.id,
                chat_id=destination.chat_id,
                telegram_chat_id=destination.telegram_id,
                reply_to_message_id=destination.reply_id,
                message_thread_id=destination.thread_id,
                key=key,
                existing_id=intent.id,
                source={
                    "asset_id": str(files[0].id),
                    "start": item.start,
                    "duration": item.duration,
                },
            )
        else:
            await self.delivery.enqueue_assets(
                db,
                self.jobs,
                delivery_id=intent.id,
                user_id=actor.id,
                items=assets,
                first_kind=files[0].kind,
                as_document=item.kind == "document",
                library_track=caption is not None,
            )
        return Enqueued(id=intent.id)


async def send_audio(
    db: AsyncSession,
    jobs: JobService,
    uid: UUID,
    chat: int,
    media_id: UUID,
    key: str,
    request_id: UUID | None = None,
    *,
    cached: bool = False,
    button_id: UUID | None = None,
) -> UUID:
    dependencies: list[UUID] = []
    if not cached:
        derivation, _ = await jobs.enqueue(
            db,
            "audio_derivation",
            JobResourceClass.CPU,
            f"derive:{key}",
            {"media_item_id": str(media_id), "quality_profile": "standard"},
            dedupe_key=f"audio:{media_id}:standard",
            priority=40,
            owner_user_id=uid,
            request_id=request_id,
        )
        dependencies.append(derivation.id)
    job, _ = await jobs.enqueue(
        db,
        "audio_send",
        JobResourceClass.TELEGRAM,
        f"audio_send:{key}",
        {
            "media_item_id": str(media_id),
            "chat_id": chat,
            "quality_profile": "standard",
            **({"button_id": str(button_id)} if button_id else {}),
        },
        dedupe_key=f"button:{button_id}" if button_id else f"audio_send:{media_id}:{chat}:standard",
        priority=20,
        owner_user_id=uid,
        request_id=request_id,
        depends_on_job_ids=dependencies,
    )
    return job.id


async def history(
    db: AsyncSession, actor: Actor, offset: int = 0, *, limit: int = 30, active: bool = False
) -> Queue:
    rows = (
        (
            await db.execute(
                text("""
        WITH page AS (
            SELECT * FROM downloads.requests r WHERE user_id=:uid
              AND (NOT :active OR status IN ('received','queued','running') OR EXISTS (
                  SELECT 1 FROM delivery.deliveries d WHERE d.download_request_id=r.id
                  AND d.user_id=:uid AND d.target_kind='telegram'
                  AND d.status IN ('pending','queued','sending')
              ))
            ORDER BY created_at DESC,id OFFSET :offset LIMIT :amount
        )
        SELECT r.id,r.status,coalesce(s.title,'Сайт') AS source,i.action,r.created_at AS queued_at,
            r.item_count AS count,r.completed_item_count AS done,r.failed_item_count AS failed,
            coalesce(a.assets,0) AS assets,coalesce(a.ready,0) AS ready,
            f.request_id IS NOT NULL AS deferred,j.next_attempt,d.status AS delivery,
            coalesce(i.error_code,CASE WHEN d.status='failed' THEN d.last_error_code END,j.error) AS error,a.label
        FROM page r JOIN downloads.request_items i ON i.request_id=r.id AND i.position=1
        LEFT JOIN sources.sources s ON s.id=i.source_id
        LEFT JOIN downloads.deferred f ON f.request_id=r.id
        LEFT JOIN LATERAL (SELECT id,status,last_error_code FROM delivery.deliveries
            WHERE download_request_id=r.id AND user_id=:uid AND target_kind='telegram' ORDER BY created_at ASC LIMIT 1) d ON true
        LEFT JOIN LATERAL (SELECT count(*) AS assets,count(*) FILTER(WHERE di.status='sent') AS ready,
            left(max(f.title) FILTER(WHERE NOT f.is_private AND f.deleted_at IS NULL),100) AS label
            FROM delivery.delivery_items di LEFT JOIN gallery.library f ON f.user_id=:uid AND f.asset_id=di.asset_id
            WHERE di.delivery_id=d.id) a ON true
        LEFT JOIN LATERAL (SELECT min(available_at) FILTER(WHERE status='retry_wait') AS next_attempt,
            max(last_error_code) FILTER(WHERE status='failed') AS error
            FROM jobs.jobs WHERE request_id=r.id) j ON true
        ORDER BY r.created_at DESC,r.id
    """),
                {"uid": actor.id, "offset": offset, "amount": limit + 1, "active": active},
            )
        )
        .mappings()
        .all()
    )
    edits = (
        await db.execute(
            text("""
        SELECT j.id,j.status,coalesce(left(f.title,120),'Медиафайл') AS title,
            out_file.asset_id AS output,j.created_at
        FROM jobs.jobs j LEFT JOIN gallery.library f ON f.asset_id=CAST(j.payload->>'asset_id' AS uuid)
            AND f.user_id=j.owner_user_id AND NOT f.is_private AND f.deleted_at IS NULL
        LEFT JOIN gallery.library out_file ON out_file.asset_id=CAST(j.result->>'asset_id' AS uuid)
            AND out_file.user_id=j.owner_user_id AND NOT out_file.is_private AND out_file.deleted_at IS NULL
        WHERE j.owner_user_id=:uid AND j.type IN ('media_edit','telegram_import')
            AND (NOT :active OR j.status IN ('pending','leased','running','retry_wait'))
        ORDER BY j.created_at DESC LIMIT 30
    """),
            {"uid": actor.id, "active": active},
        )
    ).mappings()
    return Queue(
        items=[
            QueueItem.model_validate(
                {
                    **r,
                    "error": FAILURE_MESSAGES.get(r["error"], "Не удалось завершить запрос.")
                    if r["error"]
                    else None,
                }
            )
            for r in rows[:limit]
        ],
        more=len(rows) > limit,
        edits=[EditorTask.model_validate(r) for r in edits],
    )
