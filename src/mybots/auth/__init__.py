"""Framework-independent authentication module for Telegram Mini App / WebApp."""

from __future__ import annotations

from mybots.auth.errors import (
    AuthError,
    ExpiredInitDataError,
    FutureInitDataError,
    InitDataReplayError,
    InvalidInitDataError,
    SessionExpiredError,
    SessionNotFoundError,
    SessionRevokedError,
    UserBlockedAuthError,
)
from mybots.auth.models import (
    AuthenticatedSession,
    TelegramWebAppInitData,
    TelegramWebAppUser,
    WebAppSession,
)
from mybots.auth.repository import AuthRepository
from mybots.auth.sessions import TelegramWebAppAuthService
from mybots.auth.telegram_webapp import validate_telegram_webapp_init_data

__all__ = [
    "AuthError",
    "AuthRepository",
    "AuthenticatedSession",
    "ExpiredInitDataError",
    "FutureInitDataError",
    "InitDataReplayError",
    "InvalidInitDataError",
    "SessionExpiredError",
    "SessionNotFoundError",
    "SessionRevokedError",
    "TelegramWebAppAuthService",
    "TelegramWebAppInitData",
    "TelegramWebAppUser",
    "UserBlockedAuthError",
    "WebAppSession",
    "validate_telegram_webapp_init_data",
]
