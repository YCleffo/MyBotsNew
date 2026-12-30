"""Remove accepted input through the same durable queue as Telegram replies."""

from __future__ import annotations

from collections.abc import Mapping
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from mybots.core.errors import PermanentJobError, RetryableJobError
from mybots.jobs.models import JobExecutionContext, JobResourceClass, JobResult
from mybots.jobs.service import JobService
from mybots.telegram.errors import TelegramApiError, TelegramTransportError
from mybots.telegram.gateway import TelegramGateway


async def enqueue_cleanup(
    db: AsyncSession, jobs: JobService, user_id: UUID, chat_id: int, message_id: int
) -> None:
    # Deliberately independent of the download. Cancellation or a failed
    # delete must not change whether a result can be delivered.
    await jobs.enqueue(
        db,
        "telegram_cleanup",
        JobResourceClass.TELEGRAM,
        f"telegram_cleanup:{chat_id}:{message_id}",
        {"chat_id": chat_id, "message_id": message_id},
        priority=10,
        max_attempts=3,
        owner_user_id=user_id,
    )


class TelegramCleanupJobHandler:
    job_type = "telegram_cleanup"

    def __init__(self, gateway: TelegramGateway) -> None:
        self.gateway = gateway

    async def execute(
        self, context: JobExecutionContext, payload: Mapping[str, object]
    ) -> JobResult:
        context.raise_if_cancelled()
        chat_id = int(str(payload["chat_id"]))
        message_id = int(str(payload["message_id"]))
        try:
            await self.gateway.delete_message(chat_id, message_id)
        except TelegramApiError as exc:
            if exc.status_code == 400 and "not found" in str(exc).lower():
                return JobResult(True, {"already_deleted": True})
            if exc.retryable:
                raise RetryableJobError(
                    "Telegram message deletion is temporarily unavailable",
                    "telegram_cleanup_retryable",
                    exc.retry_after,
                ) from exc
            raise PermanentJobError(
                "Telegram message cannot be deleted", "telegram_cleanup_permanent"
            ) from exc
        except TelegramTransportError as exc:
            raise RetryableJobError(
                "Telegram message deletion transport failed", "telegram_cleanup_transport"
            ) from exc
        return JobResult(True, {"deleted": True})
