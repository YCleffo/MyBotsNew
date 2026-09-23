"""Typed application errors for the durable jobs engine."""

from __future__ import annotations

from mybots.core.errors import (
    CancelledJobError,
    IdempotencyConflictError,
    InvalidJobPayloadError,
    JobNotFoundError,
    JobTimeoutError,
    MyBotsError,
    PermanentJobError,
    RetryableJobError,
    StaleLeaseError,
    UnknownJobTypeError,
)

__all__ = [
    "CancelledJobError",
    "DependencyBlockedError",
    "DuplicateHandlerError",
    "IdempotencyConflictError",
    "InvalidJobPayloadError",
    "JobClaimError",
    "JobNotFoundError",
    "JobTimeoutError",
    "PermanentJobError",
    "RetryableJobError",
    "SelfDependencyError",
    "StaleLeaseError",
    "UnknownJobTypeError",
]


class DependencyBlockedError(MyBotsError):
    def __init__(self, job_id: str, unmet_deps: list[str]) -> None:
        super().__init__(
            f"Job {job_id} is blocked by unmet dependencies: {unmet_deps}",
            code="dependency_blocked",
        )
        self.job_id = job_id
        self.unmet_deps = unmet_deps


class SelfDependencyError(MyBotsError):
    def __init__(self, job_id: str) -> None:
        super().__init__(f"Job {job_id} cannot depend on itself.", code="self_dependency")
        self.job_id = job_id


class DuplicateHandlerError(MyBotsError):
    def __init__(self, job_type: str) -> None:
        super().__init__(
            f"A handler is already registered for job type {job_type!r}.",
            code="duplicate_job_handler",
        )
        self.job_type = job_type


class JobClaimError(MyBotsError):
    def __init__(self, detail: str) -> None:
        super().__init__(f"Failed to claim job: {detail}", code="job_claim_error")
