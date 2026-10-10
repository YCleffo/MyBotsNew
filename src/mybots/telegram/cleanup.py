"""Best-effort, durably retried deletion of accepted input messages."""

from __future__ import annotations

from collections.abc import Mapping

from mybots.core.errors import PermanentJobError, RetryableJobError
from mybots.jobs.models import JobExecutionContext, JobResult
from mybots.telegram.errors import TelegramApiError, TelegramTransportError
from mybots.telegram.gateway import TelegramGateway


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
