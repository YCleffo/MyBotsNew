"""Short-lived Telegram messages for slow private downloads.

Only the polling owner runs this loop. It never holds a database connection over a
Telegram request and never makes the download or delivery wait for a status edit.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from uuid import UUID

import structlog
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mybots.jobs.service import JobService
from mybots.telegram.cleanup import enqueue_cleanup
from mybots.telegram.errors import TelegramApiError, TelegramTransportError
from mybots.telegram.gateway import TelegramGateway

log = structlog.get_logger(__name__)

# The status index covers active deliveries. On restart, recover the IDs of
# any notices whose final delivery was committed while polling was stopped.
_PENDING = text("""
SELECT d.id,d.user_id,d.telegram_chat_id AS chat,d.message_thread_id AS thread_id,
       (d.response_metadata->>'progress_id')::bigint AS message_id,
       d.response_metadata->>'progress_text' AS previous,
       (d.status IN ('sent','failed','cancelled') OR
        coalesce(r.status IN ('failed','cancelled'),false)) AS finished,
       d.download_request_id AS request_id, nullif(s.title,'Generic Web') AS site,
       r.item_count, r.completed_item_count+r.failed_item_count+r.cancelled_item_count AS done,
       files.total AS file_count, files.ready AS files_ready,
       CASE
         WHEN j.status='retry_wait' THEN 'retry'
         WHEN d.kind='video_note' THEN 'circle'
         WHEN j.payload ? 'song_update' THEN 'song'
         WHEN d.status='sending' THEN 'sending'
         WHEN d.status='queued' OR r.status IN ('completed','partially_completed') THEN 'preparing'
         WHEN r.status IN ('received','queued') THEN 'queued'
         WHEN files.active THEN 'downloading'
         WHEN files.retrying THEN 'retry'
         ELSE 'resolving'
       END AS phase
FROM delivery.deliveries d
JOIN core.telegram_identities t ON t.user_id=d.user_id AND t.telegram_user_id=d.telegram_chat_id
LEFT JOIN downloads.requests r ON r.id=d.download_request_id AND r.user_id=d.user_id
LEFT JOIN downloads.request_items i ON i.request_id=r.id AND i.position=1
LEFT JOIN sources.sources s ON s.id=i.source_id
LEFT JOIN jobs.jobs j ON j.id=d.job_id
LEFT JOIN LATERAL (
    SELECT count(*) AS total, count(*) FILTER (WHERE a.status='succeeded') AS ready,
           bool_or(a.status IN ('pending','leased','running')) AS active,
           bool_or(a.status='retry_wait') AS retrying
    FROM jobs.jobs a WHERE a.request_id=r.id AND a.type='asset_acquisition'
) files ON true
WHERE d.target_kind='telegram' AND d.telegram_chat_id>0
  AND (d.id=ANY(CAST(:tracked AS uuid[])) OR (
      d.status IN ('pending','queued','sending')
      AND d.created_at<=now()-interval '1 second'
      AND (r.origin_kind='telegram_bot' OR d.kind='video_note' OR j.payload ? 'song_update')
      AND NOT EXISTS(SELECT 1 FROM downloads.deferred f WHERE f.request_id=r.id)
  ))
ORDER BY d.created_at,d.id
""")


_PHASES = {
    "queued": "⏳ В очереди · /queue",
    "resolving": "🔎 Проверяю ссылку…",
    "downloading": "⬇️ Скачиваю файлы…",
    "preparing": "📦 Готовлю к отправке…",
    "sending": "📤 Отправляю в Telegram…",
    "circle": "🎥 Готовлю кружок…",
    "song": "🔎 Ищу трек…",
    "retry": "⏳ Повторю попытку чуть позже…",
}


@dataclass(frozen=True, slots=True)
class Notice:
    id: UUID
    user_id: UUID
    chat: int
    thread_id: int | None
    message_id: int | None
    previous: str | None
    finished: bool
    request_id: UUID | None
    site: str | None
    item_count: int | None
    done: int | None
    file_count: int
    files_ready: int
    phase: str

    def body(self) -> str:
        line = _PHASES[self.phase]
        if not self.request_id:
            return line
        if self.phase == "downloading" and self.item_count == 1 and self.file_count > 1:
            line = f"⬇️ Скачиваю файлы… Готово {self.files_ready} из {self.file_count}"
        label = (
            (self.site or "Загрузка")
            if self.item_count == 1
            else f"Обработано ссылок — {self.done} из {self.item_count}"
        )
        return f"{line}\n{label} · №{str(self.request_id)[-8:]}"


class TelegramProgress:
    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], gateway: TelegramGateway, jobs: JobService
    ):
        self.sessions = sessions
        self.gateway = gateway
        self.jobs = jobs
        self.tracked: set[UUID] | None = None
        self.next_edit: dict[UUID, float] = {}
        self.paused_until = 0.0
        self.unsaved: dict[Notice, int] = {}

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.tick()
            except Exception as exc:
                log.warning("progress_tick_failed", kind=type(exc).__name__)
            try:
                await asyncio.wait_for(stop.wait(), timeout=1)
            except TimeoutError:
                pass

    async def pending(self) -> list[Notice]:
        async with self.sessions() as db:
            if self.tracked is None:
                self.tracked = set(
                    await db.scalars(
                        text("""
                    SELECT id FROM delivery.deliveries WHERE response_metadata ? 'progress_id'
                """)
                    )
                )
            rows = await db.execute(_PENDING, {"tracked": list(self.tracked)})
            return [Notice(**row) for row in rows.mappings()]

    async def tick(self) -> None:
        # Retry the database write without posting a second Telegram message.
        for notice, mid in list(self.unsaved.items()):
            await self._remember(notice, mid)
            del self.unsaved[notice]
        notices = await self.pending()
        self.tracked = {n.id for n in notices if n.message_id}
        now = time.monotonic()
        self.next_edit = {
            n.id: self.next_edit[n.id]
            for n in notices
            if self.next_edit.get(n.id, 0) > now and not n.finished
        }
        batch: dict[int, Notice] = {}
        for notice in notices:
            if notice.finished:
                if notice.message_id:
                    async with self.sessions.begin() as db:
                        await self._finish(db, notice, notice.message_id)
                    self.tracked.discard(notice.id)
            elif (
                now >= self.paused_until
                and len(batch) < 6
                and notice.id not in self.next_edit
                and notice.body() != notice.previous
            ):
                batch.setdefault(notice.chat, notice)
        await asyncio.gather(*(self._publish(n) for n in batch.values()))

    async def _finish(self, db: AsyncSession, notice: Notice, message_id: int) -> None:
        # The cleanup queue retries failed deletes independently of the result.
        await enqueue_cleanup(db, self.jobs, notice.user_id, notice.chat, message_id)
        await db.execute(
            text("""
            UPDATE delivery.deliveries SET response_metadata=response_metadata-'progress_id'-'progress_text'
            WHERE id=:id
        """),
            {"id": notice.id},
        )

    async def _publish(self, notice: Notice) -> None:
        body = notice.body()
        try:
            async with asyncio.timeout(4):
                mid = await self.gateway.progress_message(
                    notice.chat, body, notice.message_id, notice.thread_id
                )
        except TelegramApiError as exc:
            if exc.status_code == 429:
                self.paused_until = max(
                    self.paused_until, time.monotonic() + max(1, exc.retry_after or 5)
                )
            self.next_edit[notice.id] = time.monotonic() + 5 if exc.retryable else float("inf")
            return
        except (TimeoutError, TelegramTransportError) as exc:
            # A missing response to sendMessage may mean a message was created.
            unknown = isinstance(exc, TimeoutError) or exc.outcome_unknown
            self.next_edit[notice.id] = (
                float("inf") if unknown and not notice.message_id else time.monotonic() + 5
            )
            return
        self.next_edit[notice.id] = time.monotonic() + 2
        try:
            await self._remember(notice, mid)
        except SQLAlchemyError:
            self.unsaved[notice] = mid
            log.warning("progress_save_deferred")

    async def _remember(self, notice: Notice, mid: int) -> None:
        async with self.sessions.begin() as db:
            status = await db.scalar(
                text("""
                UPDATE delivery.deliveries SET response_metadata=response_metadata ||
                    jsonb_build_object('progress_id',CAST(:mid AS bigint),'progress_text',CAST(:body AS text))
                WHERE id=:id RETURNING status
            """),
                {"mid": mid, "body": notice.body(), "id": notice.id},
            )
            if status in (None, "sent", "failed", "cancelled"):
                await self._finish(db, notice, mid)
            elif self.tracked is not None:
                self.tracked.add(notice.id)
