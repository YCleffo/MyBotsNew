"""Concrete implementation of JobRepository using PostgreSQL 18 and SQLAlchemy 2.x async."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from mybots.core.ids import new_id
from mybots.db.models.jobs import JobAttemptRow, JobDependencyRow, JobRow
from mybots.jobs.errors import (
    SelfDependencyError,
    StaleLeaseError,
)
from mybots.jobs.models import (
    Job,
    JobAttempt,
    JobAttemptStatus,
    JobResourceClass,
    JobStatus,
)


def _now() -> datetime:
    return datetime.now(tz=UTC)


def _job_from_row(row: JobRow) -> Job:
    return Job(
        id=row.id,
        type=row.type,
        resource_class=JobResourceClass(row.resource_class),
        status=JobStatus(row.status),
        priority=row.priority,
        queue_name=row.queue_name,
        owner_user_id=row.owner_user_id,
        request_id=row.request_id,
        request_item_id=row.request_item_id,
        media_item_id=row.media_item_id,
        parent_job_id=row.parent_job_id,
        payload_version=row.payload_version,
        payload=row.payload or {},
        result=row.result,
        idempotency_key=row.idempotency_key,
        concurrency_key=row.concurrency_key,
        dedupe_key=row.dedupe_key,
        attempt_count=row.attempt_count,
        max_attempts=row.max_attempts,
        timeout_seconds=row.timeout_seconds,
        available_at=row.available_at,
        lease_owner=row.lease_owner,
        lease_token=row.lease_token,
        lease_until=row.lease_until,
        heartbeat_at=row.heartbeat_at,
        cancel_requested_at=row.cancel_requested_at,
        started_at=row.started_at,
        finished_at=row.finished_at,
        last_error_code=row.last_error_code,
        last_error_message=row.last_error_message,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _attempt_from_row(row: JobAttemptRow) -> JobAttempt:
    return JobAttempt(
        id=row.id,
        job_id=row.job_id,
        attempt_no=row.attempt_no,
        worker_id=row.worker_id,
        status=JobAttemptStatus(row.status),
        lease_token=row.lease_token,
        started_at=row.started_at,
        finished_at=row.finished_at,
        error_code=row.error_code,
        error_message=row.error_message,
        metrics=row.metrics or {},
    )


class JobRepositoryImpl:
    """PostgreSQL-backed JobRepository using atomic FOR UPDATE SKIP LOCKED."""

    async def get_job(self, session: AsyncSession, job_id: uuid.UUID) -> Job | None:
        row = await session.get(JobRow, job_id)
        return _job_from_row(row) if row else None

    async def get_job_by_idempotency_key(
        self, session: AsyncSession, job_type: str, idempotency_key: str
    ) -> Job | None:
        stmt = select(JobRow).where(
            JobRow.type == job_type,
            JobRow.idempotency_key == idempotency_key,
        )
        row = (await session.execute(stmt)).scalar_one_or_none()
        return _job_from_row(row) if row else None

    async def enqueue(
        self,
        session: AsyncSession,
        job: Job,
        depends_on_job_ids: Sequence[uuid.UUID] | None = None,
    ) -> tuple[Job, bool]:
        """Atomically enqueue a job with (type, idempotency_key) conflict handling."""
        # Reject self-dependency defensively
        if depends_on_job_ids and job.id in depends_on_job_ids:
            raise SelfDependencyError(str(job.id))

        # Check existing
        existing = await self.get_job_by_idempotency_key(session, job.type, job.idempotency_key)
        if existing is not None:
            return existing, False

        now = _now()
        insert_stmt = (
            pg_insert(JobRow)
            .values(
                id=job.id,
                type=job.type,
                queue_name=job.queue_name,
                resource_class=job.resource_class.value,
                status=job.status.value,
                priority=job.priority,
                owner_user_id=job.owner_user_id,
                request_id=job.request_id,
                request_item_id=job.request_item_id,
                media_item_id=job.media_item_id,
                parent_job_id=job.parent_job_id,
                payload_version=job.payload_version,
                payload=job.payload,
                result=job.result,
                idempotency_key=job.idempotency_key,
                concurrency_key=job.concurrency_key,
                dedupe_key=job.dedupe_key,
                attempt_count=job.attempt_count,
                max_attempts=job.max_attempts,
                timeout_seconds=job.timeout_seconds,
                available_at=job.available_at,
                created_at=now,
                updated_at=now,
            )
            .on_conflict_do_nothing(index_elements=["type", "idempotency_key"])
            .returning(JobRow.id)
        )

        res = await session.execute(insert_stmt)
        inserted_id = res.scalar_one_or_none()

        if inserted_id is None:
            # Race condition: duplicate winner
            existing = await self.get_job_by_idempotency_key(session, job.type, job.idempotency_key)
            assert existing is not None
            return existing, False

        # Persist dependencies
        if depends_on_job_ids:
            for dep_id in depends_on_job_ids:
                session.add(
                    JobDependencyRow(
                        job_id=job.id,
                        depends_on_job_id=dep_id,
                        created_at=now,
                    )
                )
            await session.flush()

        return job, True

    async def claim_next_job(
        self,
        session: AsyncSession,
        worker_id: str,
        lease_seconds: int,
        resource_classes: Sequence[JobResourceClass] | None = None,
        per_user_concurrency: int = 2,
        queue_name: str | None = None,
    ) -> tuple[Job, JobAttempt] | None:
        """Claim next eligible job using FOR UPDATE SKIP LOCKED.

        Ensures:
          1. status in ('pending', 'retry_wait')
          2. available_at <= now()
          3. lease is absent or expired (lease_until is null or < now())
          4. all dependencies in job_dependencies have succeeded
          5. per-user active running jobs limit is respected
          6. sorted by priority ASC, available_at ASC, created_at ASC
        """
        now = _now()

        # Dependencies subquery: true if ANY dependency is NOT succeeded
        DepJob = aliased(JobRow)
        unmet_dep_subq = (
            select(1)
            .select_from(JobDependencyRow)
            .join(DepJob, JobDependencyRow.depends_on_job_id == DepJob.id)
            .where(JobDependencyRow.job_id == JobRow.id)
            .where(DepJob.status != JobStatus.SUCCEEDED.value)
        )

        query = (
            select(JobRow)
            .where(JobRow.status.in_([JobStatus.PENDING.value, JobStatus.RETRY_WAIT.value]))
            .where(JobRow.available_at <= now)
            .where((JobRow.lease_until.is_(None)) | (JobRow.lease_until < now))
            .where(~unmet_dep_subq.exists())
        )

        if queue_name is not None:
            query = query.where(JobRow.queue_name == queue_name)

        if resource_classes:
            query = query.where(JobRow.resource_class.in_([rc.value for rc in resource_classes]))

        # Ordering: priority (asc: 1 highest), then age
        query = query.order_by(
            JobRow.priority.asc(), JobRow.available_at.asc(), JobRow.created_at.asc()
        )
        query = query.limit(1).with_for_update(skip_locked=True)

        res = await session.execute(query)
        job_row = res.scalar_one_or_none()

        if job_row is None:
            return None

        # Check per-user limit if owner is set
        if job_row.owner_user_id is not None:
            active_for_user = await session.scalar(
                select(func.count())
                .select_from(JobRow)
                .where(JobRow.owner_user_id == job_row.owner_user_id)
                .where(JobRow.status == JobStatus.RUNNING.value)
                .where(JobRow.lease_until > now)
            )
            if (active_for_user or 0) >= per_user_concurrency:
                # User concurrency reached, skip this job
                return None

        # Atomically transition to RUNNING with lease token
        new_token = uuid.uuid4().hex
        next_attempt_no = job_row.attempt_count + 1
        lease_until = now + timedelta(seconds=lease_seconds)

        job_row.status = JobStatus.RUNNING.value
        job_row.lease_owner = worker_id
        job_row.lease_token = new_token
        job_row.lease_until = lease_until
        job_row.heartbeat_at = now
        job_row.attempt_count = next_attempt_no
        job_row.updated_at = now
        if job_row.started_at is None:
            job_row.started_at = now

        attempt_id = new_id()
        attempt_row = JobAttemptRow(
            id=attempt_id,
            job_id=job_row.id,
            attempt_no=next_attempt_no,
            worker_id=worker_id,
            status=JobAttemptStatus.RUNNING.value,
            lease_token=new_token,
            started_at=now,
            metrics={},
        )
        session.add(attempt_row)
        await session.flush()

        return _job_from_row(job_row), _attempt_from_row(attempt_row)

    async def heartbeat(
        self,
        session: AsyncSession,
        job_id: uuid.UUID,
        lease_token: str,
        extension_seconds: int,
    ) -> None:
        """Extend lease duration for active job and attempt."""
        now = _now()
        new_until = now + timedelta(seconds=extension_seconds)

        res = await session.execute(
            update(JobRow)
            .where(JobRow.id == job_id)
            .where(JobRow.lease_token == lease_token)
            .where(JobRow.status == JobStatus.RUNNING.value)
            .values(
                heartbeat_at=now,
                lease_until=new_until,
                updated_at=now,
            )
            .returning(JobRow.id)
        )
        if res.scalar_one_or_none() is None:
            raise StaleLeaseError(str(job_id))
        await session.flush()

    async def complete(
        self,
        session: AsyncSession,
        job_id: uuid.UUID,
        lease_token: str,
        result_data: dict[str, Any] | None = None,
    ) -> None:
        """Atomically mark job succeeded and clear lease fields."""
        now = _now()

        res = await session.execute(
            update(JobRow)
            .where(JobRow.id == job_id)
            .where(JobRow.lease_token == lease_token)
            .where(JobRow.status == JobStatus.RUNNING.value)
            .values(
                status=JobStatus.SUCCEEDED.value,
                result=result_data,
                lease_owner=None,
                lease_token=None,
                lease_until=None,
                finished_at=now,
                updated_at=now,
            )
            .returning(JobRow.id)
        )
        if res.scalar_one_or_none() is None:
            raise StaleLeaseError(str(job_id))

        await session.execute(
            update(JobAttemptRow)
            .where(JobAttemptRow.job_id == job_id)
            .where(JobAttemptRow.lease_token == lease_token)
            .values(
                status=JobAttemptStatus.SUCCEEDED.value,
                finished_at=now,
            )
        )
        await session.flush()

    async def fail(
        self,
        session: AsyncSession,
        job_id: uuid.UUID,
        lease_token: str,
        error_code: str,
        error_message: str,
        retry_delay_seconds: float | None = None,
    ) -> None:
        """Handle job failure: retry_wait or permanent terminal failure."""
        now = _now()
        job = await session.get(JobRow, job_id)
        if not job or job.lease_token != lease_token or job.status != JobStatus.RUNNING.value:
            raise StaleLeaseError(str(job_id))

        bounded_error = error_message[:2048] if error_message else None

        # Determine if retryable
        can_retry = (
            retry_delay_seconds is not None
            and job.attempt_count < job.max_attempts
            and job.cancel_requested_at is None
        )

        if can_retry:
            assert retry_delay_seconds is not None
            available_at = now + timedelta(seconds=retry_delay_seconds)
            job.status = JobStatus.RETRY_WAIT.value
            job.available_at = available_at
        else:
            job.status = JobStatus.FAILED.value
            job.finished_at = now

        job.last_error_code = error_code[:128]
        job.last_error_message = bounded_error
        job.lease_owner = None
        job.lease_token = None
        job.lease_until = None
        job.updated_at = now

        await session.execute(
            update(JobAttemptRow)
            .where(JobAttemptRow.job_id == job_id)
            .where(JobAttemptRow.lease_token == lease_token)
            .values(
                status=JobAttemptStatus.FAILED.value,
                error_code=error_code[:128],
                error_message=bounded_error,
                finished_at=now,
            )
        )
        await session.flush()

    async def cancel(self, session: AsyncSession, job_id: uuid.UUID) -> Job | None:
        """Cancel job immediately if pending/retry_wait, or set cancel_requested_at if running."""
        now = _now()
        job_row = await session.get(JobRow, job_id)
        if not job_row:
            return None

        if job_row.status in (JobStatus.PENDING.value, JobStatus.RETRY_WAIT.value):
            job_row.status = JobStatus.CANCELLED.value
            job_row.finished_at = now
            job_row.updated_at = now
        elif job_row.status == JobStatus.RUNNING.value:
            job_row.cancel_requested_at = now
            job_row.updated_at = now

        await session.flush()
        return _job_from_row(job_row)

    async def reclaim_expired_leases(
        self, session: AsyncSession, queue_name: str | None = None
    ) -> int:
        """Reclaim running jobs whose lease_until timestamp has passed."""
        now = _now()
        stmt = (
            select(JobRow)
            .where(JobRow.status == JobStatus.RUNNING.value)
            .where(JobRow.lease_until < now)
        )
        if queue_name is not None:
            stmt = stmt.where(JobRow.queue_name == queue_name)
        stmt = stmt.with_for_update(skip_locked=True)
        expired_jobs = (await session.execute(stmt)).scalars().all()
        reclaimed_count = len(expired_jobs)

        for job in expired_jobs:
            # Mark current attempt as lease_lost
            if job.lease_token:
                await session.execute(
                    update(JobAttemptRow)
                    .where(JobAttemptRow.job_id == job.id)
                    .where(JobAttemptRow.lease_token == job.lease_token)
                    .values(
                        status=JobAttemptStatus.LEASE_LOST.value,
                        finished_at=now,
                    )
                )

            # Requeue if attempts remain, else fail
            if job.attempt_count < job.max_attempts and job.cancel_requested_at is None:
                job.status = JobStatus.RETRY_WAIT.value
                job.available_at = now
            else:
                job.status = JobStatus.FAILED.value
                job.finished_at = now

            job.lease_owner = None
            job.lease_token = None
            job.lease_until = None
            job.updated_at = now

        if reclaimed_count > 0:
            await session.flush()

        return reclaimed_count
