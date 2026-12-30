"""JobService — application service for managing job submission, cancellation, and lifecycle."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING, cast
from uuid import UUID

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.core.ids import new_id
from mybots.core.types import JSONObject
from mybots.jobs.errors import InvalidJobPayloadError, JobNotFoundError
from mybots.jobs.models import (
    Job,
    JobResourceClass,
    JobStatus,
)

if TYPE_CHECKING:
    from mybots.jobs.repository import JobRepository

log = structlog.get_logger(__name__)

# Max serialized payload size in bytes (64 KB)
MAX_PAYLOAD_BYTES = 64 * 1024


def _now() -> datetime:
    return datetime.now(tz=UTC)


class JobService:
    """Coordinates job creation, dependency validation, cancellation, and status retrieval."""

    def __init__(self, repository: JobRepository) -> None:
        self._repo = repository

    async def enqueue(
        self,
        session: AsyncSession,
        job_type: str,
        resource_class: JobResourceClass,
        idempotency_key: str,
        payload: Mapping[str, object],
        payload_version: int = 1,
        priority: int = 100,
        owner_user_id: UUID | None = None,
        request_id: UUID | None = None,
        request_item_id: UUID | None = None,
        media_item_id: UUID | None = None,
        parent_job_id: UUID | None = None,
        timeout_seconds: int | None = None,
        max_attempts: int = 5,
        available_at: datetime | None = None,
        depends_on_job_ids: Sequence[UUID] | None = None,
        concurrency_key: str | None = None,
        dedupe_key: str | None = None,
        queue_name: str = "default",
    ) -> tuple[Job, bool]:
        """Enqueue a job with bounded JSON payload and database idempotency.

        Returns (job, created).
        """
        # Validate payload size and serializability
        try:
            serialized = json.dumps(payload)
            if len(serialized.encode("utf-8")) > MAX_PAYLOAD_BYTES:
                raise InvalidJobPayloadError(
                    f"Payload size ({len(serialized)} bytes) exceeds limit of {MAX_PAYLOAD_BYTES} bytes."
                )
        except (TypeError, ValueError) as exc:
            raise InvalidJobPayloadError(f"Payload must be JSON serializable: {exc}") from exc

        validated_payload = cast(JSONObject, json.loads(serialized))

        job = Job(
            id=new_id(),
            type=job_type,
            queue_name=queue_name,
            resource_class=resource_class,
            status=JobStatus.PENDING,
            idempotency_key=idempotency_key,
            priority=priority,
            owner_user_id=owner_user_id,
            request_id=request_id,
            request_item_id=request_item_id,
            media_item_id=media_item_id,
            parent_job_id=parent_job_id,
            payload_version=payload_version,
            payload=validated_payload,
            concurrency_key=concurrency_key,
            dedupe_key=dedupe_key,
            max_attempts=max_attempts,
            timeout_seconds=timeout_seconds,
            available_at=available_at or _now(),
            created_at=_now(),
            updated_at=_now(),
        )

        persisted_job, created = await self._repo.enqueue(session, job, depends_on_job_ids)

        log.info(
            "job_enqueued",
            job_id=str(persisted_job.id),
            job_type=job_type,
            created=created,
            idempotency_key=idempotency_key,
        )
        return persisted_job, created

    async def get_job(self, session: AsyncSession, job_id: UUID) -> Job:
        """Fetch job or raise JobNotFoundError."""
        job = await self._repo.get_job(session, job_id)
        if job is None:
            raise JobNotFoundError(str(job_id))
        return job

    async def cancel_job(self, session: AsyncSession, job_id: UUID) -> Job:
        """Request job cancellation.

        Pending/retry_wait jobs are cancelled immediately; running jobs receive cancel_requested_at.
        """
        job = await self._repo.cancel(session, job_id)
        if job is None:
            raise JobNotFoundError(str(job_id))
        log.info("job_cancel_requested", job_id=str(job_id), status=job.status.value)
        return job

    async def request_cancel(self, session: AsyncSession, job_id: UUID) -> bool:
        """Request job cancellation (E11)."""
        cancelled = await self._repo.request_cancel(session, job_id)
        log.info("job_cancel_requested", job_id=str(job_id), cancelled=cancelled)
        return cancelled

    async def acknowledge_cancel(
        self, session: AsyncSession, job_id: UUID, lease_token: str
    ) -> bool:
        """Acknowledge cancellation of running job by current lease holder (E11)."""
        acked = await self._repo.acknowledge_cancel(session, job_id, lease_token)
        log.info("job_cancel_acknowledged", job_id=str(job_id), acknowledged=acked)
        return acked

    async def reclaim_expired_leases(self, session: AsyncSession) -> int:
        """Scan and recover stale running jobs whose lease_until has expired."""
        count = await self._repo.reclaim_expired_leases(session)
        if count > 0:
            log.warning("expired_leases_reclaimed", count=count)
        return count

    async def propagate_dependency_failures(self, session: AsyncSession) -> int:
        """Scan and propagate failed/cancelled dependencies to blocked child jobs (E18)."""
        count = await self._repo.propagate_dependency_failures(session)
        if count > 0:
            log.info("job_dependencies_propagated", count=count)
        return count
