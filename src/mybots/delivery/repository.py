from __future__ import annotations

from typing import Protocol
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from mybots.delivery.models import Delivery


class DeliveryRepository(Protocol):
    async def create_intent(
        self,
        session: AsyncSession,
        *,
        user_id: UUID,
        chat_id: UUID | None,
        telegram_chat_id: int,
        reply_to_message_id: int | None,
        message_thread_id: int | None,
        download_request_id: UUID,
    ) -> Delivery: ...
    async def get_delivery(self, session: AsyncSession, delivery_id: UUID) -> Delivery | None: ...
    async def find_by_request(self, session: AsyncSession, request_id: UUID) -> Delivery | None: ...
