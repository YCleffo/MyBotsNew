from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.core.ids import new_id
from mybots.db.models.delivery import DeliveryItemRow, DeliveryRow
from mybots.delivery.models import (
    Delivery,
    DeliveryItem,
    DeliveryItemStatus,
    DeliveryStatus,
    DeliveryTargetKind,
)


def now() -> datetime:
    return datetime.now(UTC)


def _domain(row: DeliveryRow, items: list[DeliveryItemRow]) -> Delivery:
    return Delivery(
        id=row.id,
        user_id=row.user_id,
        chat_id=row.chat_id,
        target_kind=DeliveryTargetKind(row.target_kind),
        status=DeliveryStatus(row.status),
        idempotency_key=row.idempotency_key,
        telegram_chat_id=row.telegram_chat_id,
        reply_to_message_id=row.reply_to_message_id,
        message_thread_id=row.message_thread_id,
        download_request_id=row.download_request_id,
        kind=row.kind,
        job_id=row.job_id,
        items=tuple(
            DeliveryItem(
                asset_id=i.asset_id,
                position=i.position,
                status=DeliveryItemStatus(i.status),
                caption=i.caption,
                metadata=i.metadata_,
                telegram_message_id=i.telegram_message_id,
                telegram_file_id=i.telegram_file_id,
                telegram_file_unique_id=i.telegram_file_unique_id,
            )
            for i in items
        ),
        created_at=row.created_at,
    )


class DeliveryRepositoryImpl:
    async def create_intent(
        self,
        session: AsyncSession,
        *,
        user_id: UUID,
        chat_id: UUID | None,
        telegram_chat_id: int,
        reply_to_message_id: int | None,
        message_thread_id: int | None,
        download_request_id: UUID | None = None,
        idempotency_key: str | None = None,
        target_kind: DeliveryTargetKind = DeliveryTargetKind.TELEGRAM,
    ) -> Delivery:
        if idempotency_key is None and download_request_id is None:
            raise ValueError("A delivery requires a request or an idempotency key")
        key = idempotency_key or f"telegram_request:{download_request_id}:{telegram_chat_id}"
        await session.execute(
            insert(DeliveryRow)
            .values(
                id=new_id(),
                user_id=user_id,
                chat_id=chat_id,
                target_kind=target_kind.value,
                status="pending",
                idempotency_key=key,
                telegram_chat_id=telegram_chat_id,
                reply_to_message_id=reply_to_message_id,
                message_thread_id=message_thread_id,
                download_request_id=download_request_id,
                response_metadata={},
                created_at=now(),
                updated_at=now(),
            )
            .on_conflict_do_nothing(index_elements=["target_kind", "idempotency_key"])
        )
        row = (
            await session.execute(
                select(DeliveryRow).where(
                    DeliveryRow.target_kind == target_kind.value, DeliveryRow.idempotency_key == key
                )
            )
        ).scalar_one()
        return _domain(row, [])

    async def get_delivery(self, session: AsyncSession, delivery_id: UUID) -> Delivery | None:
        row = await session.get(DeliveryRow, delivery_id)
        if row is None:
            return None
        items = (
            (
                await session.execute(
                    select(DeliveryItemRow)
                    .where(DeliveryItemRow.delivery_id == delivery_id)
                    .order_by(DeliveryItemRow.position)
                )
            )
            .scalars()
            .all()
        )
        return _domain(row, list(items))

    async def find_by_request(self, session: AsyncSession, request_id: UUID) -> Delivery | None:
        row = (
            await session.execute(
                select(DeliveryRow).where(DeliveryRow.download_request_id == request_id)
            )
        ).scalar_one_or_none()
        return await self.get_delivery(session, row.id) if row else None

    async def populate_items(
        self, session: AsyncSession, delivery_id: UUID, assets: list[tuple[UUID, int, str | None]]
    ) -> None:
        if not assets:
            return
        updated = now()
        await session.execute(
            insert(DeliveryItemRow).on_conflict_do_nothing(
                index_elements=["delivery_id", "asset_id"]
            ),
            [
                {
                    "delivery_id": delivery_id,
                    "asset_id": asset_id,
                    "position": position,
                    "caption": caption,
                    "metadata_": {},
                    "status": "pending",
                    "response_metadata": {},
                    "updated_at": updated,
                }
                for asset_id, position, caption in assets
            ],
            execution_options={"render_nulls": True},
        )

    async def set_planned(self, session: AsyncSession, delivery_id: UUID, kind: str) -> None:
        await session.execute(
            update(DeliveryRow)
            .where(DeliveryRow.id == delivery_id)
            .values(kind=kind, updated_at=now())
        )

    async def set_queued(self, session: AsyncSession, delivery_id: UUID, job_id: UUID) -> None:
        await session.execute(
            update(DeliveryRow)
            .where(DeliveryRow.id == delivery_id)
            .where(DeliveryRow.status == "pending")
            .values(status="queued", job_id=job_id, updated_at=now())
        )

    async def mark_sending(self, session: AsyncSession, delivery_id: UUID) -> None:
        await session.execute(
            update(DeliveryRow)
            .where(DeliveryRow.id == delivery_id)
            .where(DeliveryRow.status.in_(["queued", "sending"]))
            .values(status="sending", updated_at=now())
        )
        await session.execute(
            update(DeliveryItemRow)
            .where(DeliveryItemRow.delivery_id == delivery_id)
            .where(DeliveryItemRow.status == "pending")
            .values(status="sending", updated_at=now())
        )

    async def mark_item_sent(
        self, session: AsyncSession, delivery_id: UUID, asset_id: UUID, response: dict[str, Any]
    ) -> None:
        message_id = response.get("message_id")
        file = next(
            (
                response.get(k)
                for k in ("photo", "video", "video_note", "audio", "document")
                if response.get(k)
            ),
            None,
        )
        if isinstance(file, list):
            file_list = cast(list[Any], file)
            file = file_list[-1] if file_list else None
        file_data = cast(dict[str, Any], file) if isinstance(file, dict) else None
        await session.execute(
            update(DeliveryItemRow)
            .where(DeliveryItemRow.delivery_id == delivery_id, DeliveryItemRow.asset_id == asset_id)
            .where(DeliveryItemRow.status != "sent")
            .values(
                status="sent",
                telegram_message_id=message_id,
                telegram_file_id=file_data.get("file_id") if file_data else None,
                telegram_file_unique_id=file_data.get("file_unique_id") if file_data else None,
                response_metadata=response,
                send_started_at=None,
                sent_at=now(),
                updated_at=now(),
            )
        )

    async def begin_media_send(
        self, session: AsyncSession, delivery_id: UUID, assets: list[UUID]
    ) -> bool:
        started = (
            (
                await session.execute(
                    update(DeliveryItemRow)
                    .where(
                        DeliveryItemRow.delivery_id == delivery_id,
                        DeliveryItemRow.asset_id.in_(assets),
                        DeliveryItemRow.send_started_at.is_(None),
                        DeliveryItemRow.status.in_(["pending", "sending"]),
                    )
                    .values(send_started_at=now(), updated_at=now())
                    .returning(DeliveryItemRow.asset_id)
                )
            )
            .scalars()
            .all()
        )
        return len(started) == len(assets)

    async def reset_media_send(
        self, session: AsyncSession, delivery_id: UUID, assets: list[UUID]
    ) -> None:
        await session.execute(
            update(DeliveryItemRow)
            .where(
                DeliveryItemRow.delivery_id == delivery_id,
                DeliveryItemRow.asset_id.in_(assets),
                DeliveryItemRow.status != "sent",
            )
            .values(send_started_at=None, updated_at=now())
        )

    async def begin_text_send(self, session: AsyncSession, delivery_id: UUID) -> bool:
        started = await session.scalar(
            update(DeliveryRow)
            .where(
                DeliveryRow.id == delivery_id,
                DeliveryRow.status == "sending",
                DeliveryRow.last_error_code.is_distinct_from("telegram_send_started"),
            )
            .values(last_error_code="telegram_send_started", updated_at=now())
            .returning(DeliveryRow.id)
        )
        return started is not None

    async def mark_item_failed(
        self, session: AsyncSession, delivery_id: UUID, asset_id: UUID, code: str, message: str
    ) -> None:
        await session.execute(
            update(DeliveryItemRow)
            .where(DeliveryItemRow.delivery_id == delivery_id, DeliveryItemRow.asset_id == asset_id)
            .where(DeliveryItemRow.status != "sent")
            .values(
                status="failed",
                last_error_code=code,
                last_error_message=message[:2048],
                updated_at=now(),
            )
        )

    async def mark_sent(
        self, session: AsyncSession, delivery_id: UUID, *, telegram_message_id: int | None = None
    ) -> None:
        await session.execute(
            update(DeliveryRow)
            .where(DeliveryRow.id == delivery_id)
            .values(
                status="sent",
                sent_at=now(),
                updated_at=now(),
                telegram_message_id=telegram_message_id,
                last_error_code=None,
                last_error_message=None,
            )
        )

    async def mark_failed(
        self, session: AsyncSession, delivery_id: UUID, code: str, message: str
    ) -> None:
        await session.execute(
            update(DeliveryRow)
            .where(DeliveryRow.id == delivery_id)
            .where(DeliveryRow.status.not_in(["sent", "cancelled"]))
            .values(
                status="failed",
                last_error_code=code,
                last_error_message=message[:2048],
                updated_at=now(),
            )
        )
        await session.execute(
            update(DeliveryItemRow)
            .where(DeliveryItemRow.delivery_id == delivery_id)
            .where(DeliveryItemRow.status != "sent")
            .values(
                status="failed",
                last_error_code=code[:128],
                last_error_message=message[:2048],
                updated_at=now(),
            )
        )

    async def record_transient_error(
        self, session: AsyncSession, delivery_id: UUID, code: str, message: str
    ) -> None:
        await session.execute(
            update(DeliveryRow)
            .where(DeliveryRow.id == delivery_id)
            .where(DeliveryRow.status.in_(["queued", "sending"]))
            .values(
                last_error_code=code[:128],
                last_error_message=message[:2048],
                updated_at=now(),
            )
        )

    async def mark_cancelled(self, session: AsyncSession, delivery_id: UUID) -> None:
        await session.execute(
            update(DeliveryRow)
            .where(DeliveryRow.id == delivery_id)
            .values(status="cancelled", updated_at=now())
        )
        await session.execute(
            update(DeliveryItemRow)
            .where(DeliveryItemRow.delivery_id == delivery_id, DeliveryItemRow.status != "sent")
            .values(status="cancelled", updated_at=now())
        )
