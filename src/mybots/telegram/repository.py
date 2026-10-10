"""Persistence for the Telegram inbox and offset checkpoint."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.db.models.telegram import TelegramPollingStateRow, TelegramUpdateRow
from mybots.telegram.models import TelegramUpdate


def _now() -> datetime:
    return datetime.now(UTC)


class TelegramUpdateRepository:
    async def offset(self, session: AsyncSession, bot_key: str) -> int | None:
        return await session.scalar(
            select(TelegramPollingStateRow.last_update_id).where(
                TelegramPollingStateRow.bot_key == bot_key
            )
        )

    async def accept(self, session: AsyncSession, bot_key: str, update: TelegramUpdate) -> bool:
        message = update.message
        callback = update.raw.get("callback_query")
        statement = (
            insert(TelegramUpdateRow)
            .values(
                update_id=update.update_id,
                chat_id=message.chat.id if message else None,
                message_id=message.message_id if message else None,
                update_type="message"
                if message
                else "callback_query"
                if isinstance(callback, dict)
                else "unsupported",
                raw_payload=update.raw,
                received_at=_now(),
                status="received",
            )
            .on_conflict_do_nothing(index_elements=["update_id"])
            .returning(TelegramUpdateRow.update_id)
        )
        inserted = (await session.execute(statement)).scalar_one_or_none() is not None
        # Advancing the checkpoint is in the same transaction as inbox acceptance/request creation.
        await session.execute(
            insert(TelegramPollingStateRow)
            .values(bot_key=bot_key, last_update_id=update.update_id, updated_at=_now())
            .on_conflict_do_update(
                index_elements=["bot_key"],
                set_={"last_update_id": update.update_id, "updated_at": _now()},
                where=TelegramPollingStateRow.last_update_id < update.update_id,
            )
        )
        return inserted

    async def mark_processed(
        self, session: AsyncSession, update_id: int, error: str | None = None
    ) -> None:
        row = await session.get(TelegramUpdateRow, update_id)
        if row is not None:
            row.status = "processed" if error is None else "failed"
            row.error = error[:2048] if error else None
            row.processed_at = _now()
