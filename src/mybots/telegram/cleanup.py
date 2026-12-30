"""Remove a private link only after the corresponding file has been delivered."""

from __future__ import annotations

from collections.abc import Mapping

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.core.errors import PermanentJobError, RetryableJobError
from mybots.delivery.models import Delivery, DeliveryTargetKind
from mybots.jobs.models import JobExecutionContext, JobResourceClass, JobResult
from mybots.jobs.service import JobService
from mybots.telegram.errors import TelegramApiError, TelegramTransportError
from mybots.telegram.gateway import TelegramGateway


async def after_file_sent(db: AsyncSession, jobs: JobService, delivery: Delivery) -> None:
    chat = delivery.telegram_chat_id
    mid = delivery.reply_to_message_id
    if not (
        delivery.download_request_id
        and delivery.target_kind == DeliveryTargetKind.TELEGRAM
        and chat
        and chat > 0
        and mid
    ):
        return
    # A caption, a command or a message with a comment must never be removed.
    eligible = await db.scalar(
        text("""SELECT 1 FROM downloads.requests r
            JOIN downloads.request_items i ON i.request_id=r.id AND i.position=1
            JOIN telegram.updates u ON u.update_id=r.telegram_update_id
            JOIN core.telegram_identities t ON t.user_id=r.user_id AND t.telegram_user_id=:chat
            JOIN core.user_settings s ON s.user_id=r.user_id
            WHERE r.id=:rid AND r.user_id=:uid AND r.origin_kind='telegram_bot'
              AND r.status='completed' AND r.item_count=1 AND i.status='completed'
              AND u.chat_id=:chat AND u.message_id=:mid AND r.telegram_message_id=:mid
              AND u.raw_payload->'message'->'chat'->>'type'='private'
              AND btrim(u.raw_payload->'message'->>'text')=i.original_url
              AND coalesce(s.interface->>'keep_links','false')='false'"""),
        {"rid": delivery.download_request_id, "uid": delivery.user_id, "chat": chat, "mid": mid},
    )
    if eligible:
        await jobs.enqueue(
            db,
            "telegram_cleanup",
            JobResourceClass.TELEGRAM,
            f"telegram_cleanup:{chat}:{mid}",
            {"chat_id": chat, "message_id": mid},
            priority=10,
            max_attempts=3,
            owner_user_id=delivery.user_id,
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
