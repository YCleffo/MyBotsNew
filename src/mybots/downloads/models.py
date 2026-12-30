"""Domain models and canonical enums for the downloads module."""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID

from mybots.core.types import JSONObject


class DownloadAction(enum.StrEnum):
    """Corresponds to ``downloads.download_action`` PostgreSQL enum."""

    AUTO = "auto"
    ALL = "all"
    VIDEO = "video"
    AUDIO = "audio"
    IMAGE = "image"
    DOCUMENT = "document"
    VIDEO_NOTE = "video_note"
    METADATA_ONLY = "metadata_only"


class DownloadRequestStatus(enum.StrEnum):
    """Corresponds to ``downloads.download_request_status`` PostgreSQL enum."""

    RECEIVED = "received"
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    PARTIALLY_COMPLETED = "partially_completed"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def is_terminal(self) -> bool:
        return self in (
            DownloadRequestStatus.COMPLETED,
            DownloadRequestStatus.PARTIALLY_COMPLETED,
            DownloadRequestStatus.FAILED,
            DownloadRequestStatus.CANCELLED,
        )


class DownloadItemStatus(enum.StrEnum):
    """Corresponds to ``downloads.download_item_status`` PostgreSQL enum."""

    RECEIVED = "received"
    NORMALIZED = "normalized"
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def is_terminal(self) -> bool:
        return self in (
            DownloadItemStatus.COMPLETED,
            DownloadItemStatus.FAILED,
            DownloadItemStatus.CANCELLED,
        )


@dataclass(frozen=True, slots=True)
class DownloadRequest:
    id: UUID
    user_id: UUID
    chat_id: UUID | None
    telegram_update_id: int | None
    telegram_message_id: int | None
    status: DownloadRequestStatus
    raw_input: str
    item_count: int
    completed_count: int
    failed_count: int
    cancelled_count: int
    created_at: datetime
    origin_kind: str | None = None
    origin_request_key: str | None = None
    correlation_id: str = ""
    started_at: datetime | None = None
    finished_at: datetime | None = None
    cancelled_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class DownloadRequestItem:
    id: UUID
    request_id: UUID
    source_id: UUID | None
    position: int
    action: DownloadAction
    status: DownloadItemStatus
    original_url: str
    normalized_url: str | None
    url_hash: str
    external_id: str | None
    options: JSONObject
    error_code: str | None
    error_message: str | None
    created_at: datetime
    started_at: datetime | None = None
    finished_at: datetime | None = None


def _empty_items() -> list[DownloadRequestItem]:
    return []


@dataclass(frozen=True, slots=True)
class DownloadRequestAggregate:
    request: DownloadRequest
    items: list[DownloadRequestItem] = field(default_factory=_empty_items)


def _empty_options() -> JSONObject:
    return {}


@dataclass(frozen=True, slots=True)
class DownloadRequestCreateInput:
    user_id: UUID
    chat_id: UUID | None = None
    telegram_update_id: int | None = None
    telegram_message_id: int | None = None
    origin_kind: str | None = "telegram_bot"
    origin_request_key: str | None = None
    correlation_id: str | None = None
    raw_input: str = ""
    requested_action: DownloadAction = DownloadAction.AUTO
    options: JSONObject = field(default_factory=_empty_options)
