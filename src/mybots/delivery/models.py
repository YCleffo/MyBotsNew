from __future__ import annotations

import enum
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID


def _empty_metadata() -> dict[str, Any]:
    return {}


class DeliveryStatus(enum.StrEnum):
    PENDING = "pending"
    QUEUED = "queued"
    SENDING = "sending"
    SENT = "sent"
    FAILED = "failed"
    CANCELLED = "cancelled"


class DeliveryItemStatus(enum.StrEnum):
    PENDING = "pending"
    SENDING = "sending"
    SENT = "sent"
    FAILED = "failed"
    CANCELLED = "cancelled"


class DeliveryTargetKind(enum.StrEnum):
    TELEGRAM = "telegram"
    MIRROR = "mirror"


@dataclass(frozen=True, slots=True)
class DeliveryItem:
    asset_id: UUID
    position: int
    status: DeliveryItemStatus = DeliveryItemStatus.PENDING
    caption: str | None = None
    metadata: dict[str, Any] = field(default_factory=_empty_metadata)
    telegram_message_id: int | None = None
    telegram_file_id: str | None = None
    telegram_file_unique_id: str | None = None


@dataclass(frozen=True, slots=True)
class Delivery:
    id: UUID
    user_id: UUID
    chat_id: UUID | None
    target_kind: DeliveryTargetKind
    status: DeliveryStatus
    idempotency_key: str
    telegram_chat_id: int | None
    reply_to_message_id: int | None
    message_thread_id: int | None
    download_request_id: UUID | None
    kind: str | None = None
    job_id: UUID | None = None
    items: tuple[DeliveryItem, ...] = ()
    created_at: datetime | None = None
