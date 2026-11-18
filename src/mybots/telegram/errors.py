"""Typed, token-safe Telegram transport errors."""

from __future__ import annotations


class TelegramError(Exception):
    def __init__(self, message: str, *, code: str = "telegram_error") -> None:
        super().__init__(message)
        self.code = code


class TelegramApiError(TelegramError):
    def __init__(self, status_code: int, description: str, retry_after: int | None = None) -> None:
        super().__init__(
            f"Telegram API returned HTTP {status_code}: {description}", code="telegram_api"
        )
        self.status_code = status_code
        self.retry_after = retry_after

    @property
    def retryable(self) -> bool:
        return self.status_code == 429 or self.status_code >= 500

    @property
    def permanent(self) -> bool:
        return self.status_code in {400, 401, 403, 404, 409}


class TelegramTransportError(TelegramError):
    def __init__(self, detail: str, *, outcome_unknown: bool = False) -> None:
        super().__init__(f"Telegram transport error: {detail}", code="telegram_transport")
        self.outcome_unknown = outcome_unknown
