"""Domain models and canonical enums for the durable jobs engine."""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from uuid import UUID


def _empty_dict() -> dict[str, Any]:
    return {}


class JobStatus(enum.StrEnum):
    """Corresponds to ``jobs.job_status`` PostgreSQL enum."""

    PENDING = "pending"
    LEASED = "leased"
    RUNNING = "running"
    RETRY_WAIT = "retry_wait"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def is_terminal(self) -> bool:
        return self in (
            JobStatus.SUCCEEDED,
            JobStatus.FAILED,
            JobStatus.CANCELLED,
        )


class JobAttemptStatus(enum.StrEnum):
    """Corresponds to ``jobs.job_attempt_status`` PostgreSQL enum."""

    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    LEASE_LOST = "lease_lost"


class JobResourceClass(enum.StrEnum):
    """Corresponds to ``jobs.job_resource_class`` PostgreSQL enum."""

    IO = "io"
    NETWORK = "network"
    CPU = "cpu"
    GPU = "gpu"
    TELEGRAM = "telegram"


@dataclass(frozen=True, slots=True)
class Job:
    id: UUID
    type: str
    resource_class: JobResourceClass
    status: JobStatus
    idempotency_key: str
    priority: int = 100
    queue_name: str = "default"
    owner_user_id: UUID | None = None
    request_id: UUID | None = None
    request_item_id: UUID | None = None
    media_item_id: UUID | None = None
    parent_job_id: UUID | None = None
    payload_version: int = 1
    payload: dict[str, Any] = field(default_factory=_empty_dict)
    result: dict[str, Any] | None = None
    concurrency_key: str | None = None
    dedupe_key: str | None = None
    attempt_count: int = 0
    max_attempts: int = 5
    timeout_seconds: int | None = None
    available_at: datetime = field(default_factory=lambda: datetime.now())
    lease_owner: str | None = None
    lease_token: str | None = None
    lease_until: datetime | None = None
    heartbeat_at: datetime | None = None
    cancel_requested_at: datetime | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    last_error_code: str | None = None
    last_error_message: str | None = None
    created_at: datetime = field(default_factory=lambda: datetime.now())
    updated_at: datetime = field(default_factory=lambda: datetime.now())


@dataclass(frozen=True, slots=True)
class JobAttempt:
    id: UUID
    job_id: UUID
    attempt_no: int
    worker_id: str
    status: JobAttemptStatus
    lease_token: str | None
    started_at: datetime
    finished_at: datetime | None = None
    error_code: str | None = None
    error_message: str | None = None
    metrics: dict[str, Any] = field(default_factory=_empty_dict)


@dataclass(frozen=True, slots=True)
class JobExecutionContext:
    """Context passed to a JobHandler during execution.

    Contains no DB sessions or aiogram objects.
    """

    job: Job
    attempt_no: int
    worker_id: str
    lease_token: str


@dataclass(frozen=True, slots=True)
class JobResult:
    """Result returned by a JobHandler."""

    success: bool
    data: dict[str, Any] = field(default_factory=_empty_dict)
    error_code: str | None = None
    error_message: str | None = None
    retryable: bool = False
