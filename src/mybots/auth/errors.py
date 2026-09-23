"""Typed domain errors for Telegram WebApp authentication and session management."""

from __future__ import annotations

from mybots.core.errors import MyBotsError


class AuthError(MyBotsError):
    """Base error for authentication failures."""


class InvalidInitDataError(AuthError):
    """Raised when Telegram WebApp initData has an invalid signature, malformed query, or missing hash."""

    def __init__(
        self, detail: str = "Invalid Telegram WebApp initData signature or format."
    ) -> None:
        super().__init__(detail, code="invalid_init_data")


class ExpiredInitDataError(AuthError):
    """Raised when Telegram WebApp initData auth_date exceeds max allowed age."""

    def __init__(self, auth_age_seconds: float, max_age_seconds: int) -> None:
        super().__init__(
            f"Telegram WebApp initData has expired ({auth_age_seconds:.0f}s old, max {max_age_seconds}s).",
            code="expired_init_data",
        )
        self.auth_age_seconds = auth_age_seconds
        self.max_age_seconds = max_age_seconds


class FutureInitDataError(AuthError):
    """Raised when Telegram WebApp initData auth_date is too far in the future (clock skew)."""

    def __init__(self, skew_seconds: float, max_skew_seconds: int) -> None:
        super().__init__(
            f"Telegram WebApp initData auth_date is {skew_seconds:.0f}s in the future (max allowed {max_skew_seconds}s).",
            code="future_init_data",
        )
        self.skew_seconds = skew_seconds
        self.max_skew_seconds = max_skew_seconds


class InitDataReplayError(AuthError):
    """Raised when the same initData hash has already been used to initiate an active session."""

    def __init__(self, detail: str = "Telegram WebApp initData replay detected.") -> None:
        super().__init__(detail, code="init_data_replay")


class SessionExpiredError(AuthError):
    """Raised when a WebApp session has expired."""

    def __init__(self, detail: str = "WebApp session has expired.") -> None:
        super().__init__(detail, code="session_expired")


class SessionRevokedError(AuthError):
    """Raised when a WebApp session has been revoked."""

    def __init__(self, detail: str = "WebApp session has been revoked.") -> None:
        super().__init__(detail, code="session_revoked")


class SessionNotFoundError(AuthError):
    """Raised when a WebApp session token does not match any known session."""

    def __init__(self, detail: str = "WebApp session not found.") -> None:
        super().__init__(detail, code="session_not_found")


class UserBlockedAuthError(AuthError):
    """Raised when an authenticated user is blocked and not permitted to start a session."""

    def __init__(self, detail: str = "User account is blocked.") -> None:
        super().__init__(detail, code="user_blocked")
