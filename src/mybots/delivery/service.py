from __future__ import annotations

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from mybots.db.repositories.delivery import DeliveryRepositoryImpl
from mybots.delivery.models import Delivery


class DeliveryService:
    def __init__(self, repository: DeliveryRepositoryImpl) -> None:
        self.repository = repository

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
