"""JobRepository Protocol defining storage operations for durable jobs."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Protocol
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from mybots.jobs.models import (
    Job,
    JobAttempt,
    JobResourceClass,
)


class JobRepository(Protocol):
    """Persistence interface for durable jobs schema."""

    async def get_job(self, session: AsyncSession, job_id: UUID) -> Job | None:
        """Fetch job by ID."""
        ...

    async def get_job_by_idempotency_key(
        self, session: AsyncSession, job_type: str, idempotency_key: str
    ) -> Job | None:
        """Fetch job by (type, idempotency_key) unique pair."""
        ...

    async def enqueue(
        self,
        session: AsyncSession,
        job: Job,
        depends_on_job_ids: Sequence[UUID] | None = None,
    ) -> tuple[Job, bool]:
        """Atomically enqueue a job with idempotency.

        Returns (job, created).  If (type, idempotency_key) already exists,
        returns existing job with ``created=False``.
        """
        ...

    async def claim_next_job(
        self,
        session: AsyncSession,
        worker_id: str,
        lease_seconds: int,
        resource_classes: Sequence[JobResourceClass] | None = None,
        per_user_concurrency: int = 2,
        queue_name: str | None = None,
    ) -> tuple[Job, JobAttempt] | None:
        """Atomically claim the next eligible runnable job using FOR UPDATE SKIP LOCKED.

        Ensures all dependencies are succeeded and per-user concurrency is respected.
        """
        ...

    async def heartbeat(
        self,
        session: AsyncSession,
        job_id: UUID,
        lease_token: str,
        extension_seconds: int,
    ) -> None:
        """Extend the lease of a currently running job.  Raises StaleLeaseError if token is lost."""
        ...

    async def complete(
        self,
        session: AsyncSession,
        job_id: UUID,
        lease_token: str,
        result_data: dict[str, Any] | None = None,
    ) -> None:
        """Mark a job as succeeded and record attempt completion.  Raises StaleLeaseError on token mismatch."""
        ...

    async def fail(
        self,
        session: AsyncSession,
        job_id: UUID,
        lease_token: str,
        error_code: str,
        error_message: str,
        retry_delay_seconds: float | None = None,
    ) -> None:
        """Mark attempt failed and transition job to retry_wait or terminal failed."""
        ...

    async def cancel(self, session: AsyncSession, job_id: UUID) -> Job | None:
        """Request cancellation.  Pending/retry_wait jobs cancel immediately; running get cancel_requested_at."""
        ...

    async def reclaim_expired_leases(
        self, session: AsyncSession, queue_name: str | None = None
    ) -> int:
        """Find jobs with expired leases, mark attempt lease_lost, and reset job for retry."""
        ...
