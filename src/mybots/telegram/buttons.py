"""Result buttons stay bound to their original recipient and Telegram message."""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mybots.core.errors import PermanentJobError, RetryableJobError
from mybots.db.models.delivery import DeliveryItemRow, DeliveryRow
from mybots.db.models.jobs import JobRow
from mybots.db.models.telegram import TelegramActionTokenRow
from mybots.jobs.models import JobExecutionContext, JobResourceClass, JobResult
from mybots.jobs.service import JobService
from mybots.telegram.errors import TelegramApiError, TelegramTransportError
from mybots.telegram.gateway import TelegramGateway


def _buttons(payload: Mapping[str, object]) -> dict[str, str]:
    """Preserve the order and original labels, including numbered album actions."""
    result: dict[str, str] = {}
    actions = payload.get("actions")
    if isinstance(actions, list):
        for entry in cast(list[object], actions):
            if isinstance(entry, dict):
                action = cast(dict[str, object], entry)
                token, label = action.get("token"), action.get("text")
                if isinstance(token, str) and isinstance(label, str):
                    result[token] = label
    return result


def actions_markup(payload: Mapping[str, object]) -> dict[str, object] | None:
    buttons = _buttons(payload)
    return _markup(buttons) if buttons else None


def _markup(labels: dict[str, str]) -> dict[str, object]:
    buttons = [{"text": label, "callback_data": f"act:{token}"} for token, label in labels.items()]
    return {"inline_keyboard": [buttons[i : i + 2] for i in range(0, len(buttons), 2)]}


async def keyboard_message(
    db: AsyncSession, delivery_id: UUID, owner: UUID, chat: int
) -> int | None:
    original = await db.get(DeliveryRow, delivery_id)
    if not original or original.user_id != owner or original.telegram_chat_id != chat:
        return None
    # Albums get a separate message because sendMediaGroup has no keyboard.
    album = await db.scalar(
        select(DeliveryRow).where(
            DeliveryRow.target_kind == "telegram",
            DeliveryRow.idempotency_key == f"telegram_album_actions:{delivery_id}",
            DeliveryRow.user_id == owner,
            DeliveryRow.telegram_chat_id == chat,
        )
    )
    if album:
        return album.telegram_message_id if album.status == "sent" else None
    return await db.scalar(
        select(DeliveryItemRow.telegram_message_id).where(
            DeliveryItemRow.delivery_id == delivery_id,
            DeliveryItemRow.position == 1,
            DeliveryItemRow.status == "sent",
        )
    )


async def available_button(db: AsyncSession, button_id: UUID) -> bool:
    # Serialize two taps against each other and the completion transaction.
    if not await db.get(TelegramActionTokenRow, button_id, with_for_update=True):
        return False
    pending = await db.scalar(
        select(JobRow.id)
        .where(
            JobRow.dedupe_key == f"button:{button_id}",
            JobRow.status.in_(("pending", "leased", "running", "retry_wait")),
        )
        .limit(1)
    )
    return pending is None


async def finish_button(db: AsyncSession, jobs: JobService, job: JobRow) -> None:
    """Consume only a confirmed media send, never an error reply or failed encode."""
    raw = job.payload.get("button_id")
    if not isinstance(raw, str) or (job.result or {}).get("files") != 1:
        return
    button = await db.get(TelegramActionTokenRow, UUID(raw), with_for_update=True)
    if not button or not button.delivery_id or not button.user_id:
        return
    kind = "audio" if job.type == "audio_send" else "video_note"
    if button.user_id != job.owner_user_id or button.action_kind != kind:
        return
    await db.delete(button)
    await jobs.enqueue(
        db,
        "telegram_buttons",
        JobResourceClass.TELEGRAM,
        f"buttons:{button.id}",
        {"original_id": str(button.delivery_id), "chat_id": button.chat_id},
        owner_user_id=button.user_id,
        priority=10,
        max_attempts=5,
        concurrency_key=f"buttons:{button.delivery_id}",
    )


class ButtonUpdateHandler:
    job_type = "telegram_buttons"

    def __init__(self, sessions: async_sessionmaker[AsyncSession], gateway: TelegramGateway):
        self.sessions = sessions
        self.gateway = gateway

    async def execute(
        self, context: JobExecutionContext, payload: Mapping[str, object]
    ) -> JobResult:
        owner = context.job.owner_user_id
        chat = int(str(payload["chat_id"]))
        original = UUID(str(payload["original_id"]))
        if not owner:
            return JobResult(True)
        async with self.sessions() as db:
            msg = await keyboard_message(db, original, owner, chat)
            data = await db.scalar(
                select(JobRow.payload)
                .join(DeliveryRow, DeliveryRow.job_id == JobRow.id)
                .where(DeliveryRow.id == original)
            )
            if not msg or not data or not (labels := _buttons(data)):
                return JobResult(True)
            # Read current state on every retry so late edits cannot resurrect a sibling.
            active = set(
                await db.scalars(
                    select(TelegramActionTokenRow.token).where(
                        TelegramActionTokenRow.token.in_(list(labels)),
                        TelegramActionTokenRow.delivery_id == original,
                        TelegramActionTokenRow.user_id == owner,
                        TelegramActionTokenRow.chat_id == chat,
                    )
                )
            )
            markup = _markup({token: label for token, label in labels.items() if token in active})
        context.raise_if_cancelled()
        try:
            await self.gateway.edit_message_reply_markup(chat, msg, markup)
        except TelegramApiError as exc:
            if exc.status_code == 400 and any(
                s in str(exc).lower() for s in ("not modified", "not found")
            ):
                return JobResult(True)
            if exc.retryable:
                raise RetryableJobError(
                    "Keyboard update delayed", "keyboard_retry", exc.retry_after
                ) from exc
            raise PermanentJobError("Cannot edit keyboard", "keyboard_rejected") from exc
        except TelegramTransportError as exc:
            raise RetryableJobError("Keyboard transport failed", "keyboard_transport") from exc
        return JobResult(True)
