from __future__ import annotations

from collections.abc import Mapping
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from mybots.db.models.jobs import JobRow
from mybots.db.repositories.delivery import DeliveryRepositoryImpl
from mybots.delivery.models import Delivery
from mybots.jobs.models import JobResourceClass
from mybots.jobs.service import JobService


class DeliveryService:
    def __init__(self, repository: DeliveryRepositoryImpl) -> None:
        self.repository = repository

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
        job, created = await jobs.enqueue(
            session,
            "delivery",
            JobResourceClass.TELEGRAM,
            key,
            {"delivery_id": str(intent.id), "text": text, "reply_markup": reply_markup},
            owner_user_id=user_id,
            priority=20,
        )
        if created and queue_name is not None:
            row = await session.get(JobRow, job.id)
            if row is not None:
                row.queue_name = queue_name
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
