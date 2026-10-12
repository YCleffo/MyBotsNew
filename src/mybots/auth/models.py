"""Domain models for Telegram Mini App / WebApp authentication."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from mybots.core.models import User
from mybots.core.types import JSONObject


@dataclass(frozen=True, slots=True)
class TelegramWebAppUser:
    """Parsed Telegram user from initData query string."""

    id: int
    first_name: str
    last_name: str | None = None
    username: str | None = None
    language_code: str | None = None
    is_premium: bool | None = None
    allows_write_to_pm: bool | None = None
    photo_url: str | None = None


@dataclass(frozen=True, slots=True)
class TelegramWebAppInitData:
    """Validated Telegram Mini App initialization payload."""

    raw_init_data: str
    init_data_hash: str
    auth_date: datetime
    hash: str
    user: TelegramWebAppUser
    query_id: str | None = None
    receiver: JSONObject | None = None
    chat: JSONObject | None = None
    chat_type: str | None = None
    chat_instance: str | None = None
    start_param: str | None = None
    can_send_after: int | None = None


@dataclass(frozen=True, slots=True)
class WebAppSession:
    """Opaque session record persisted in auth.webapp_sessions."""

    id: UUID
    user_id: UUID
    token_hash: str
    init_data_hash: str
    telegram_auth_date: datetime
    created_at: datetime
    last_seen_at: datetime
    expires_at: datetime
    csrf_token_hash: str | None = None
    revoked_at: datetime | None = None

    @property
    def is_active(self) -> bool:
        return self.revoked_at is None and datetime.now(tz=UTC) < self.expires_at

    @property
    def session_token_hash(self) -> str:
        """Alias for token_hash."""
        return self.token_hash


@dataclass(frozen=True, slots=True)
class AuthenticatedSession:
    """Result of a successful Telegram WebApp authentication flow."""

    session: WebAppSession
    user: User
    is_new_user: bool
    raw_session_token: str | None = None
