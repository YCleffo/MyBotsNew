from __future__ import annotations

from collections.abc import Mapping
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from mybots.db.repositories.delivery import DeliveryRepositoryImpl
from mybots.delivery.models import Delivery
from mybots.jobs.models import JobResourceClass
from mybots.jobs.service import JobService


class DeliveryService:
    def __init__(
        self,
        repository: DeliveryRepositoryImpl,
        *,
        video_resource: JobResourceClass = JobResourceClass.CPU,
    ) -> None:
        self.repository = repository
        self.video_resource = video_resource

    async def enqueue_assets(
        self,
        session: AsyncSession,
        jobs: JobService,
        *,
        delivery_id: UUID,
        user_id: UUID,
        items: list[tuple[UUID, int, str | None]],
        first_kind: str,
        request_id: UUID | None = None,
        as_document: bool = False,
        partial: bool = False,
        library_track: bool = False,
        actions: list[dict[str, str]] | None = None,
    ) -> None:
        await self.repository.populate_items(session, delivery_id, items)
        payload: dict[str, object] = {
            "delivery_id": str(delivery_id),
            "as_document": as_document,
            "partial": partial,
        }
        if library_track:
            payload["library_track"] = True
        if actions:
            payload["actions"] = actions
        job, _ = await jobs.enqueue(
            session,
            "delivery",
            JobResourceClass.TELEGRAM,
            f"delivery:{delivery_id}",
            payload,
            priority=20,
            owner_user_id=user_id,
            request_id=request_id,
        )
        single_kind = {"image": "photo", "video": "video", "audio": "audio"}.get(
            first_kind, "document"
        )
        await self.repository.set_planned(
            session,
            delivery_id,
            "media_group" if len(items) > 1 else "document" if as_document else single_kind,
        )
        await self.repository.set_queued(session, delivery_id, job.id)

    async def enqueue_note(
        self,
        session: AsyncSession,
        jobs: JobService,
        *,
        user_id: UUID,
        chat_id: UUID | None,
        telegram_chat_id: int,
        reply_to_message_id: int | None,
        message_thread_id: int | None,
        key: str,
        source: Mapping[str, object],
        existing_id: UUID | None = None,
        request_id: UUID | None = None,
    ) -> None:
        delivery_id = existing_id
        if delivery_id is None:
            intent = await self.repository.create_intent(
                session,
                user_id=user_id,
                chat_id=chat_id,
                telegram_chat_id=telegram_chat_id,
                reply_to_message_id=reply_to_message_id,
                message_thread_id=message_thread_id,
                idempotency_key=key,
            )
            delivery_id = intent.id
        job, _ = await jobs.enqueue(
            session,
            "delivery",
            self.video_resource,
            key,
            {**source, "delivery_id": str(delivery_id), "video_note": True},
            dedupe_key=f"button:{source['button_id']}" if "button_id" in source else None,
            owner_user_id=user_id,
            request_id=request_id,
            priority=30,
            max_attempts=3,
            timeout_seconds=900,
        )
        await self.repository.set_planned(session, delivery_id, "video_note")
        await self.repository.set_queued(session, delivery_id, job.id)

    async def enqueue_telegram_text(
        self,
        session: AsyncSession,
        jobs: JobService,
        *,
        key: str,
        user_id: UUID,
        chat_id: UUID | None,
        telegram_chat_id: int,
        reply_to_message_id: int | None,
        message_thread_id: int | None,
        text: str,
        reply_markup: Mapping[str, object] | None = None,
        queue_name: str | None = None,
        report_update: int | None = None,
        song_update: int | None = None,
        guide: str | None = None,
    ) -> None:
        intent = await self.repository.create_intent(
            session,
            user_id=user_id,
            chat_id=chat_id,
            telegram_chat_id=telegram_chat_id,
            reply_to_message_id=reply_to_message_id,
            message_thread_id=message_thread_id,
            idempotency_key=key,
        )
        job, _ = await jobs.enqueue(
            session,
            "delivery",
            JobResourceClass.TELEGRAM,
            key,
            {
                "delivery_id": str(intent.id),
                "text": text,
                "reply_markup": reply_markup,
                **({"song_update": song_update} if song_update is not None else {}),
                **({"guide": guide} if guide else {}),
                **({"report_update": report_update} if report_update is not None else {}),
            },
            owner_user_id=user_id,
            priority=20,
            queue_name=queue_name or "default",
        )
        await self.repository.set_queued(session, intent.id, job.id)

    async def create_telegram_intent(
        self,
        session: AsyncSession,
        *,
        user_id: UUID,
        chat_id: UUID | None,
        telegram_chat_id: int,
        reply_to_message_id: int | None,
        message_thread_id: int | None,
        download_request_id: UUID,
    ) -> Delivery:
        return await self.repository.create_intent(
            session,
            user_id=user_id,
            chat_id=chat_id,
            telegram_chat_id=telegram_chat_id,
            reply_to_message_id=reply_to_message_id,
            message_thread_id=message_thread_id,
            download_request_id=download_request_id,
        )
