"""Pure domain models for the core user/identity context.

Plain Python dataclasses — no SQLAlchemy, no aiogram, no framework coupling.
Repositories translate between these and ORM row objects.
All datetimes are timezone-aware (UTC from the DB via TIMESTAMPTZ).
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID


class UserStatus(enum.StrEnum):
    """Mirrors ``core.core_user_status`` PostgreSQL enum."""

    ACTIVE = "active"
    BLOCKED = "blocked"
    DELETED = "deleted"


class ChatType(enum.StrEnum):
    """Mirrors ``core.core_chat_type`` PostgreSQL enum."""

    PRIVATE = "private"
    GROUP = "group"
    SUPERGROUP = "supergroup"
    CHANNEL = "channel"


@dataclass(frozen=True, slots=True)
class User:
    id: UUID
    status: UserStatus
    display_name: str | None
    locale: str
    timezone: str
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None = None

    @property
    def is_active(self) -> bool:
        return self.status == UserStatus.ACTIVE

    @property
    def is_blocked(self) -> bool:
        return self.status == UserStatus.BLOCKED


@dataclass(frozen=True, slots=True)
class TelegramIdentity:
    """Telegram-specific identity data; separate from the domain User."""

    id: UUID
    user_id: UUID
    telegram_user_id: int  # BIGINT in DB
    username: str | None
    first_name: str | None
    last_name: str | None
    language_code: str | None
    is_bot: bool
    first_seen_at: datetime
    last_seen_at: datetime


@dataclass(frozen=True, slots=True)
class TelegramChat:
    id: UUID
    telegram_chat_id: int  # BIGINT in DB
    type: ChatType
    title: str | None
    username: str | None
    is_active: bool
    first_seen_at: datetime
    last_seen_at: datetime


@dataclass(frozen=True, slots=True)
class UserSettings:
    user_id: UUID
    preferred_download_action: str
    preferred_video_quality: str
    preferred_audio_quality: str
    send_as_document_by_default: bool
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class TelegramIdentityInput:
    """Input value object for creating/upserting a Telegram identity.

    Passed by Telegram handlers; contains no aiogram types.
    """

    telegram_user_id: int
    username: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    language_code: str | None = None
    is_bot: bool = False

    @property
    def clean_username(self) -> str | None:
        return self.username.strip() if self.username else None

    @property
    def clean_first_name(self) -> str | None:
        return self.first_name.strip() if self.first_name else None

    @property
    def clean_language_code(self) -> str | None:
        return self.language_code.strip().lower() if self.language_code else None
