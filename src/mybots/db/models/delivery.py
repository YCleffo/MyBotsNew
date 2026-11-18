from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import ENUM as PG_ENUM
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from mybots.core.types import JSONObject
from mybots.db.models.base import Base

delivery_target_kind_enum = PG_ENUM(
    "telegram", "mirror", name="delivery_target_kind", schema="delivery", create_type=False
)
delivery_kind_enum = PG_ENUM(
    "video",
    "audio",
    "document",
    "photo",
    "animation",
    "voice",
    "video_note",
    "media_group",
    name="delivery_kind",
    schema="delivery",
    create_type=False,
)
delivery_status_enum = PG_ENUM(
    "pending",
    "queued",
    "sending",
    "sent",
    "failed",
    "cancelled",
    name="delivery_status",
    schema="delivery",
    create_type=False,
)


class DeliveryRow(Base):
    __tablename__ = "deliveries"
    __table_args__ = ({"schema": "delivery"},)
    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("core.users.id"), nullable=False
    )
    chat_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("core.telegram_chats.id")
    )
    media_item_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("media.media_items.id")
    )
    asset_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("media.assets.id")
    )
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("jobs.jobs.id")
    )
    target_kind: Mapped[str] = mapped_column(delivery_target_kind_enum, nullable=False)
    kind: Mapped[str | None] = mapped_column(delivery_kind_enum)
    status: Mapped[str] = mapped_column(delivery_status_enum, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    caption: Mapped[str | None] = mapped_column(Text)
    telegram_message_id: Mapped[int | None] = mapped_column(BigInteger)
    response_metadata: Mapped[JSONObject] = mapped_column(JSONB, nullable=False, default=dict)
    last_error_code: Mapped[str | None] = mapped_column(String(128))
    last_error_message: Mapped[str | None] = mapped_column(Text)
    telegram_chat_id: Mapped[int | None] = mapped_column(BigInteger)
    reply_to_message_id: Mapped[int | None] = mapped_column(BigInteger)
    message_thread_id: Mapped[int | None] = mapped_column(BigInteger)
    download_request_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("downloads.requests.id")
    )
    created_at: Mapped[datetime] = mapped_column(nullable=False)
    sent_at: Mapped[datetime | None] = mapped_column()
    updated_at: Mapped[datetime] = mapped_column(nullable=False)


class DeliveryItemRow(Base):
    __tablename__ = "delivery_items"
    __table_args__ = ({"schema": "delivery"},)
    delivery_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("delivery.deliveries.id"), primary_key=True
    )
    asset_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("media.assets.id"), primary_key=True
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    caption: Mapped[str | None] = mapped_column(Text)
    metadata_: Mapped[JSONObject] = mapped_column("metadata", JSONB, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    telegram_message_id: Mapped[int | None] = mapped_column(BigInteger)
    telegram_file_id: Mapped[str | None] = mapped_column(Text)
    telegram_file_unique_id: Mapped[str | None] = mapped_column(Text)
    response_metadata: Mapped[JSONObject] = mapped_column(JSONB, nullable=False, default=dict)
    last_error_code: Mapped[str | None] = mapped_column(String(128))
    last_error_message: Mapped[str | None] = mapped_column(Text)
    sent_at: Mapped[datetime | None] = mapped_column()
    send_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(nullable=False)


class TelegramFileCacheRow(Base):
    """Bot-scoped reusable Telegram file ID for an available media asset."""

    __tablename__ = "telegram_file_cache"
    __table_args__ = ({"schema": "delivery"},)
    asset_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("media.assets.id", ondelete="CASCADE"), primary_key=True
    )
    file_id: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(nullable=False)
