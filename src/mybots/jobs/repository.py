"""JobRepository Protocol defining storage operations for durable jobs."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from typing import Protocol
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from mybots.core.types import JSONObject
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
        """Atomically enqueue a job with idempotency."""
        ...

    async def claim_next_job(
        self,
        session: AsyncSession,
        worker_id: str,
        lease_seconds: int,
        allowed_job_types: Collection[str] | None = None,
        resource_classes: Sequence[JobResourceClass] | None = None,
        per_user_concurrency: int = 2,
        queue_name: str | None = None,
    ) -> tuple[Job, JobAttempt] | None:
        """Atomically claim next eligible job using capability filtering, anti-starvation, and per-user limits."""
        ...

    async def heartbeat(
        self,
        session: AsyncSession,
        job_id: UUID,
        lease_token: str,
        extension_seconds: int,
    ) -> bool:
        """Extend the lease of a currently running job. Returns True if cancellation was requested. Raises StaleLeaseError if token is lost."""
        ...

    async def complete(
        self,
        session: AsyncSession,
        job_id: UUID,
        lease_token: str,
        result_data: JSONObject | None = None,
    ) -> None:
        """Mark job as succeeded. Raises StaleLeaseError on token mismatch."""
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

    async def request_cancel(self, session: AsyncSession, job_id: UUID) -> bool:
        """Request cancellation. Pending/retry_wait jobs cancel immediately; running get cancel_requested_at."""
        ...

    async def acknowledge_cancel(
        self, session: AsyncSession, job_id: UUID, lease_token: str
    ) -> bool:
        """Acknowledge cancellation of a running job by its lease holder."""
        ...

    async def cancel(self, session: AsyncSession, job_id: UUID) -> Job | None:
        """Compatibility method for request_cancel."""
        ...

    async def reclaim_expired_leases(
        self, session: AsyncSession, queue_name: str | None = None
    ) -> int:
        """Find jobs with expired leases, mark attempt lease_lost, and reset job for retry or cancel if requested."""
        ...

    async def propagate_dependency_failures(self, session: AsyncSession) -> int:
        """Propagate failure/cancellation of parent jobs to dependent child jobs."""
        ...
