"""Typed application errors for the MyBots domain.

All errors crossing service/layer boundaries must be subclasses of
``MyBotsError``.  Infrastructure exceptions (SQLAlchemy, asyncpg, httpx, …)
are caught at the repository/adapter boundary and translated here.

Never catch these generically — each error type has a distinct meaning.
"""

from __future__ import annotations


class MyBotsError(Exception):
    """Base class for all MyBots application errors."""

    def __init__(self, message: str, code: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.code = code or self.__class__.__name__


# ─── Core / users ──────────────────────────────────────────────────────────────


class UserNotFoundError(MyBotsError):
    def __init__(self, detail: str = "") -> None:
        super().__init__(
            f"User not found.{' ' + detail if detail else ''}",
            code="user_not_found",
        )


class UserBlockedError(MyBotsError):
    def __init__(self) -> None:
        super().__init__("User account is blocked.", code="user_blocked")


# ─── Access ────────────────────────────────────────────────────────────────────


class AccessDeniedError(MyBotsError):
    def __init__(self, permission: str) -> None:
        super().__init__(
            f"Access denied: permission '{permission}' is required.",
            code="access_denied",
        )
        self.permission = permission


# ─── Sources ───────────────────────────────────────────────────────────────────


class SourceNotSupportedError(MyBotsError):
    def __init__(self, url: str = "") -> None:
        super().__init__(
            f"No source adapter supports this URL.{' ' + url if url else ''}",
            code="source_not_supported",
        )


class SourceRegistryError(MyBotsError):
    def __init__(self, detail: str) -> None:
        super().__init__(detail, code="source_registry_error")


# ─── Downloads ─────────────────────────────────────────────────────────────────


class DuplicateRequestError(MyBotsError):
    def __init__(self, telegram_update_id: int) -> None:
        super().__init__(
            f"Download request for telegram_update_id={telegram_update_id} already exists.",
            code="duplicate_request",
        )
        self.telegram_update_id = telegram_update_id


class RequestNotFoundError(MyBotsError):
    def __init__(self, detail: str = "") -> None:
        super().__init__(
            f"Download request not found.{' ' + detail if detail else ''}",
            code="request_not_found",
        )


class InvalidStatusTransitionError(MyBotsError):
    def __init__(self, from_status: str, to_status: str) -> None:
        super().__init__(
            f"Invalid status transition: {from_status!r} → {to_status!r}",
            code="invalid_status_transition",
        )
        self.from_status = from_status
        self.to_status = to_status


class UrlExtractionError(MyBotsError):
    def __init__(self, detail: str) -> None:
        super().__init__(detail, code="url_extraction_error")


# ─── Jobs ──────────────────────────────────────────────────────────────────────


class JobNotFoundError(MyBotsError):
    def __init__(self, detail: str = "") -> None:
        super().__init__(
            f"Job not found.{' ' + detail if detail else ''}",
            code="job_not_found",
        )


class InvalidJobPayloadError(MyBotsError):
    def __init__(self, detail: str) -> None:
        super().__init__(detail, code="invalid_job_payload")


class StaleLeaseError(MyBotsError):
    def __init__(self, job_id: str) -> None:
        super().__init__(
            f"Lease is stale or expired for job {job_id}.",
            code="stale_lease",
        )


class UnknownJobTypeError(MyBotsError):
    def __init__(self, job_type: str) -> None:
        super().__init__(
            f"No handler registered for job type {job_type!r}.",
            code="unknown_job_type",
        )
        self.job_type = job_type


class RetryableJobError(MyBotsError):
    """Raised by a handler to signal a retryable failure."""

    def __init__(self, message: str, code: str = "retryable_error") -> None:
        super().__init__(message, code=code)


class PermanentJobError(MyBotsError):
    """Raised by a handler to signal a permanent (non-retryable) failure."""

    def __init__(self, message: str, code: str = "permanent_error") -> None:
        super().__init__(message, code=code)


class CancelledJobError(MyBotsError):
    """Raised by a handler when it detects a cancellation request."""

    def __init__(self) -> None:
        super().__init__("Job was cancelled.", code="cancelled")
