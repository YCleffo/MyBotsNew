"""SQLAlchemy ORM row models for the ``downloads`` schema."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import ENUM as PG_ENUM
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from mybots.core.types import JSONObject
from mybots.db.models.base import Base

download_request_status_enum = PG_ENUM(
    "received",
    "queued",
    "running",
    "completed",
    "partially_completed",
    "failed",
    "cancelled",
    name="download_request_status",
    schema="downloads",
    create_type=False,
)

download_item_status_enum = PG_ENUM(
    "received",
    "normalized",
    "queued",
    "running",
    "completed",
    "failed",
    "cancelled",
    name="download_item_status",
    schema="downloads",
    create_type=False,
)

download_action_enum = PG_ENUM(
    "auto",
    "all",
    "video",
    "audio",
    "image",
    "document",
    "video_note",
    "metadata_only",
    name="download_action",
    schema="downloads",
    create_type=False,
)


class DownloadRequestRow(Base):
    __tablename__ = "requests"
    __table_args__ = ({"schema": "downloads"},)

    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("core.users.id", ondelete="RESTRICT"),
        nullable=False,
    )
    chat_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("core.telegram_chats.id", ondelete="SET NULL"),
        nullable=True,
    )
    telegram_update_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    telegram_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    origin_kind: Mapped[str | None] = mapped_column(String(32), nullable=True)
    origin_request_key: Mapped[str | None] = mapped_column(String(160), nullable=True)
    correlation_id: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(
        download_request_status_enum, nullable=False, default="received"
    )
    raw_input: Mapped[str | None] = mapped_column(Text, nullable=True)
    item_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completed_item_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed_item_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cancelled_item_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(nullable=True)


class DownloadRequestItemRow(Base):
    __tablename__ = "request_items"
    __table_args__ = ({"schema": "downloads"},)

    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    request_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("downloads.requests.id", ondelete="CASCADE"),
        nullable=False,
    )
    source_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("sources.sources.id", ondelete="SET NULL"),
        nullable=True,
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    action: Mapped[str] = mapped_column(download_action_enum, nullable=False, default="auto")
    status: Mapped[str] = mapped_column(
        download_item_status_enum, nullable=False, default="received"
    )
    original_url: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    url_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    external_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    options: Mapped[JSONObject] = mapped_column(JSONB, nullable=False, default=dict)
    error_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(nullable=True)
