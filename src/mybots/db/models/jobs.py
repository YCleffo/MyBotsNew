"""SQLAlchemy ORM row models for the ``jobs`` schema."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import ForeignKey, Integer, SmallInteger, String, Text
from sqlalchemy.dialects.postgresql import ENUM as PG_ENUM
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from mybots.core.types import JSONObject
from mybots.db.models.base import Base

job_status_enum = PG_ENUM(
    "pending",
    "leased",
    "running",
    "retry_wait",
    "succeeded",
    "failed",
    "cancelled",
    name="job_status",
    schema="jobs",
    create_type=False,
)

job_attempt_status_enum = PG_ENUM(
    "running",
    "succeeded",
    "failed",
    "cancelled",
    "lease_lost",
    name="job_attempt_status",
    schema="jobs",
    create_type=False,
)

job_resource_class_enum = PG_ENUM(
    "io",
    "network",
    "cpu",
    "gpu",
    "telegram",
    name="job_resource_class",
    schema="jobs",
    create_type=False,
)


class JobRow(Base):
    __tablename__ = "jobs"
    __table_args__ = ({"schema": "jobs"},)

    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    type: Mapped[str] = mapped_column(String(64), nullable=False)
    queue_name: Mapped[str] = mapped_column(String(64), nullable=False, default="default")
    resource_class: Mapped[str] = mapped_column(job_resource_class_enum, nullable=False)
    status: Mapped[str] = mapped_column(job_status_enum, nullable=False, default="pending")
    priority: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=100)
    owner_user_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("core.users.id", ondelete="SET NULL"),
        nullable=True,
    )
    request_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("downloads.requests.id", ondelete="SET NULL"),
        nullable=True,
    )
    request_item_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("downloads.request_items.id", ondelete="SET NULL"),
        nullable=True,
    )
    media_item_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("media.media_items.id", ondelete="SET NULL"),
        nullable=True,
    )
    parent_job_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("jobs.jobs.id", ondelete="SET NULL"),
        nullable=True,
    )
    payload_version: Mapped[int] = mapped_column(SmallInteger, nullable=False, default=1)
    payload: Mapped[JSONObject] = mapped_column(JSONB, nullable=False, default=dict)
    result: Mapped[JSONObject | None] = mapped_column(JSONB, nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    concurrency_key: Mapped[str | None] = mapped_column(String(160), nullable=True)
    dedupe_key: Mapped[str | None] = mapped_column(String(160), nullable=True)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    timeout_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    available_at: Mapped[datetime] = mapped_column(nullable=False)
    lease_owner: Mapped[str | None] = mapped_column(String(128), nullable=True)
    lease_token: Mapped[str | None] = mapped_column(String(128), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(nullable=True)
    cancel_requested_at: Mapped[datetime | None] = mapped_column(nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    last_error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(nullable=False)
    updated_at: Mapped[datetime] = mapped_column(nullable=False)


class JobDependencyRow(Base):
    __tablename__ = "job_dependencies"
    __table_args__ = ({"schema": "jobs"},)

    job_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("jobs.jobs.id", ondelete="CASCADE"),
        primary_key=True,
    )
    depends_on_job_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("jobs.jobs.id", ondelete="CASCADE"),
        primary_key=True,
    )
    created_at: Mapped[datetime] = mapped_column(nullable=False)


class JobAttemptRow(Base):
    __tablename__ = "job_attempts"
    __table_args__ = ({"schema": "jobs"},)

    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    job_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("jobs.jobs.id", ondelete="CASCADE"),
        nullable=False,
    )
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False)
    worker_id: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(job_attempt_status_enum, nullable=False)
    lease_token: Mapped[str | None] = mapped_column(String(128), nullable=True)
    started_at: Mapped[datetime] = mapped_column(nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    metrics: Mapped[JSONObject] = mapped_column(JSONB, nullable=False, default=dict)
