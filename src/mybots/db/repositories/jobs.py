"""Concrete implementation of JobRepository using PostgreSQL 18 and SQLAlchemy 2.x async."""

from __future__ import annotations

import uuid
from collections.abc import Collection, Sequence
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from mybots.core.errors import IdempotencyConflictError
from mybots.core.ids import new_id
from mybots.core.types import JSONObject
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
from mybots.logging import sanitize_text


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
        payload=row.payload,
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


def _check_intent_conflict(existing: Job, requested: Job) -> None:
    """E19: Enforce that retrying with existing (type, idempotency_key) must have matching intent."""
    if (
        existing.resource_class != requested.resource_class
        or existing.payload_version != requested.payload_version
        or existing.payload != requested.payload
        or existing.owner_user_id != requested.owner_user_id
        or existing.request_id != requested.request_id
        or existing.request_item_id != requested.request_item_id
        or existing.media_item_id != requested.media_item_id
    ):
        raise IdempotencyConflictError(
            f"Job {existing.id} with type {requested.type!r} and idempotency_key "
            f"{requested.idempotency_key!r} already exists with conflicting intent."
        )


class JobRepositoryImpl:
    """PostgreSQL 18 implementation of ``JobRepository``."""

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
        if depends_on_job_ids and job.id in depends_on_job_ids:
            raise SelfDependencyError(str(job.id))

        if job.dedupe_key is not None:
            await session.execute(
                select(func.pg_advisory_xact_lock(func.hashtext(f"job_dedupe:{job.dedupe_key}")))
            )
            active_dedupe_stmt = select(JobRow).where(
                JobRow.dedupe_key == job.dedupe_key,
                JobRow.status.in_(
                    [
                        JobStatus.PENDING.value,
                        JobStatus.LEASED.value,
                        JobStatus.RUNNING.value,
                        JobStatus.RETRY_WAIT.value,
                    ]
                ),
            )
            active_dedupe_row = (await session.execute(active_dedupe_stmt)).scalars().first()
            if active_dedupe_row is not None:
                return _job_from_row(active_dedupe_row), False

        existing = await self.get_job_by_idempotency_key(session, job.type, job.idempotency_key)
        if existing is not None:
            _check_intent_conflict(existing, job)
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
            existing = await self.get_job_by_idempotency_key(session, job.type, job.idempotency_key)
            if existing is None:
                raise RuntimeError(
                    f"Concurrent conflict for job {job.id} but existing row not found"
                )
            _check_intent_conflict(existing, job)
            return existing, False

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
        allowed_job_types: Collection[str] | None = None,
        resource_classes: Sequence[JobResourceClass] | None = None,
        per_user_concurrency: int = 2,
        queue_name: str | None = None,
    ) -> tuple[Job, JobAttempt] | None:
        """Atomically claim the next eligible runnable job using capability filtering and anti-starvation."""
        if allowed_job_types is not None and len(allowed_job_types) == 0:
            return None

        now = _now()

        # Subquery checking unmet dependencies: true if any dependency is not succeeded
        DepJob = aliased(JobRow)
        unmet_dep_subq = (
            select(1)
            .select_from(JobDependencyRow)
            .join(DepJob, JobDependencyRow.depends_on_job_id == DepJob.id)
            .where(JobDependencyRow.job_id == JobRow.id)
            .where(DepJob.status != JobStatus.SUCCEEDED.value)
        )
        running = aliased(JobRow)
        active_for_owner = (
            select(func.count())
            .select_from(running)
            .where(running.owner_user_id == JobRow.owner_user_id)
            .where(running.status == JobStatus.RUNNING.value, running.lease_until > now)
            .correlate(JobRow)
            .scalar_subquery()
        )

        # A media transfer must not occupy the sender's slot for a short command.
        if queue_name == "commands":
            active_for_owner = active_for_owner.where(running.queue_name == "commands")
        elif queue_name == "default":
            active_for_owner = active_for_owner.where(running.queue_name != "commands")

        busy_key = (
            select(1)
            .where(
                running.concurrency_key == JobRow.concurrency_key,
                running.status == JobStatus.RUNNING.value,
                running.lease_until > now,
            )
            .correlate(JobRow)
            .exists()
        )
        query = (
            select(JobRow)
            .where(JobRow.status.in_([JobStatus.PENDING.value, JobStatus.RETRY_WAIT.value]))
            .where(JobRow.concurrency_key.is_(None) | ~busy_key)
            .where(JobRow.available_at <= now)
            .where((JobRow.lease_until.is_(None)) | (JobRow.lease_until < now))
            .where(~unmet_dep_subq.exists())
            .where(JobRow.owner_user_id.is_(None) | (active_for_owner < per_user_concurrency))
        )

        if allowed_job_types is not None:
            query = query.where(JobRow.type.in_(allowed_job_types))

        if queue_name is not None:
            query = query.where(JobRow.queue_name == queue_name)

        if resource_classes:
            query = query.where(JobRow.resource_class.in_([rc.value for rc in resource_classes]))

        query = query.order_by(
            JobRow.priority.asc(), JobRow.available_at.asc(), JobRow.created_at.asc()
        )
        # SQL already excludes busy owners and sources. Lock just a few fallback
        # candidates for advisory-lock races instead of loading twenty job payloads.
        query = query.limit(4).with_for_update(skip_locked=True)

        candidates = (await session.execute(query)).scalars().all()
        if not candidates:
            return None

        chosen_job: JobRow | None = None
        for candidate in candidates:
            if candidate.owner_user_id is not None:
                # E17: Coordinate owner claim using PostgreSQL advisory lock on owner_user_id
                bind = session.bind
                dialect = getattr(bind, "dialect", None)
                if dialect is not None and dialect.name == "postgresql":
                    if not await session.scalar(
                        text(
                            "SELECT pg_try_advisory_xact_lock(hashtext('job_owner:' || :owner_id))"
                        ),
                        {"owner_id": str(candidate.owner_user_id)},
                    ):
                        continue

                check = (
                    select(func.count())
                    .select_from(JobRow)
                    .where(JobRow.owner_user_id == candidate.owner_user_id)
                    .where(JobRow.status == JobStatus.RUNNING.value)
                    .where(JobRow.lease_until > now)
                )
                if queue_name == "commands":
                    check = check.where(JobRow.queue_name == "commands")
                elif queue_name == "default":
                    check = check.where(JobRow.queue_name != "commands")
                active_for_user = await session.scalar(check) or 0

                if active_for_user >= per_user_concurrency:
                    # E16: Saturated owner -> skip to next candidate so other users aren't starved!
                    continue

            if candidate.concurrency_key is not None:
                bind = session.bind
                dialect = getattr(bind, "dialect", None)
                if dialect is not None and dialect.name == "postgresql":
                    if not await session.scalar(
                        text(
                            "SELECT pg_try_advisory_xact_lock(hashtext('job_concurrency:' || :ckey))"
                        ),
                        {"ckey": candidate.concurrency_key},
                    ):
                        continue
                active_with_concurrency_key = (
                    await session.scalar(
                        select(func.count())
                        .select_from(JobRow)
                        .where(JobRow.concurrency_key == candidate.concurrency_key)
                        .where(JobRow.id != candidate.id)
                        .where(JobRow.status == JobStatus.RUNNING.value)
                        .where(JobRow.lease_until > now)
                    )
                    or 0
                )
                if active_with_concurrency_key > 0:
                    continue

            chosen_job = candidate
            break

        if chosen_job is None:
            return None

        new_token = uuid.uuid4().hex
        next_attempt_no = chosen_job.attempt_count + 1
        lease_until = now + timedelta(seconds=lease_seconds)

        chosen_job.status = JobStatus.RUNNING.value
        chosen_job.lease_owner = worker_id
        chosen_job.lease_token = new_token
        chosen_job.lease_until = lease_until
        chosen_job.heartbeat_at = now
        chosen_job.attempt_count = next_attempt_no
        chosen_job.updated_at = now
        if chosen_job.started_at is None:
            chosen_job.started_at = now

        attempt_id = new_id()
        attempt_row = JobAttemptRow(
            id=attempt_id,
            job_id=chosen_job.id,
            attempt_no=next_attempt_no,
            worker_id=worker_id,
            status=JobAttemptStatus.RUNNING.value,
            lease_token=new_token,
            started_at=now,
            metrics={},
        )
        session.add(attempt_row)
        await session.flush()

        return _job_from_row(chosen_job), _attempt_from_row(attempt_row)

    async def heartbeat(
        self,
        session: AsyncSession,
        job_id: uuid.UUID,
        lease_token: str,
        extension_seconds: int,
    ) -> bool:
        """Extend lease and return whether cancellation was requested for this job."""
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
            .returning(JobRow.cancel_requested_at)
        )
        row = res.first()
        if row is None:
            raise StaleLeaseError(str(job_id))
        await session.flush()
        return row[0] is not None

    async def complete(
        self,
        session: AsyncSession,
        job_id: uuid.UUID,
        lease_token: str,
        result_data: JSONObject | None = None,
    ) -> None:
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
        now = _now()
        job = await session.get(JobRow, job_id, with_for_update=True, populate_existing=True)
        if not job or job.lease_token != lease_token or job.status != JobStatus.RUNNING.value:
            raise StaleLeaseError(str(job_id))

        if job.cancel_requested_at is not None:
            await self.acknowledge_cancel(session, job_id, lease_token)
            return
        bounded_error = sanitize_text(error_message)[:2048] if error_message else None

        can_retry = retry_delay_seconds is not None and job.attempt_count < job.max_attempts

        if can_retry and retry_delay_seconds is not None:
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

    async def request_cancel(self, session: AsyncSession, job_id: uuid.UUID) -> bool:
        """E11: Request cancellation. Pending/retry_wait jobs cancel immediately; running get cancel_requested_at."""
        now = _now()
        job_row = await session.get(JobRow, job_id, with_for_update=True, populate_existing=True)
        if not job_row:
            return False

        if job_row.status in (JobStatus.PENDING.value, JobStatus.RETRY_WAIT.value):
            job_row.status = JobStatus.CANCELLED.value
            job_row.finished_at = now
            job_row.updated_at = now
            await session.flush()
            return True
        elif job_row.status == JobStatus.RUNNING.value:
            job_row.cancel_requested_at = now
            job_row.updated_at = now
            await session.flush()
            return True
        return False

    async def acknowledge_cancel(
        self, session: AsyncSession, job_id: uuid.UUID, lease_token: str
    ) -> bool:
        """E11: Acknowledge cancellation of running job by current lease holder."""
        now = _now()
        stmt = (
            update(JobRow)
            .where(JobRow.id == job_id)
            .where(JobRow.lease_token == lease_token)
            .where(JobRow.status == JobStatus.RUNNING.value)
            .values(
                status=JobStatus.CANCELLED.value,
                finished_at=now,
                lease_owner=None,
                lease_token=None,
                lease_until=None,
                updated_at=now,
            )
            .returning(JobRow.id)
        )
        res = await session.execute(stmt)
        if res.scalar_one_or_none() is None:
            return False

        await session.execute(
            update(JobAttemptRow)
            .where(JobAttemptRow.job_id == job_id)
            .where(JobAttemptRow.lease_token == lease_token)
            .values(
                status=JobAttemptStatus.CANCELLED.value,
                finished_at=now,
            )
        )
        await session.flush()
        return True

    async def cancel(self, session: AsyncSession, job_id: uuid.UUID) -> Job | None:
        """Compatibility wrapper for request_cancel."""
        await self.request_cancel(session, job_id)
        return await self.get_job(session, job_id)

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

            # E11: If cancellation was requested before lease expired, resolve as CANCELLED!
            if job.cancel_requested_at is not None:
                job.status = JobStatus.CANCELLED.value
                job.finished_at = now
            elif job.attempt_count < job.max_attempts:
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

    async def propagate_dependency_failures(self, session: AsyncSession) -> int:
        """E18: Propagate failure/cancellation of parent jobs to dependent child jobs."""
        now = _now()
        ParentJob = aliased(JobRow)

        # 1. Parents that FAILED -> children transition to FAILED with dependency_failed
        stmt_failed = (
            select(JobRow)
            .join(JobDependencyRow, JobDependencyRow.job_id == JobRow.id)
            .join(ParentJob, ParentJob.id == JobDependencyRow.depends_on_job_id)
            .where(JobRow.status.in_([JobStatus.PENDING.value, JobStatus.RETRY_WAIT.value]))
            .where(ParentJob.status == JobStatus.FAILED.value)
            .with_for_update(skip_locked=True)
        )
        failed_children = (await session.execute(stmt_failed)).scalars().all()
        count = 0
        for child in failed_children:
            child.status = JobStatus.FAILED.value
            child.last_error_code = "dependency_failed"
            child.last_error_message = "Parent job failed"
            child.finished_at = now
            child.updated_at = now
            count += 1

        # 2. Parents that CANCELLED -> children transition to CANCELLED with dependency_cancelled
        stmt_cancelled = (
            select(JobRow)
            .join(JobDependencyRow, JobDependencyRow.job_id == JobRow.id)
            .join(ParentJob, ParentJob.id == JobDependencyRow.depends_on_job_id)
            .where(JobRow.status.in_([JobStatus.PENDING.value, JobStatus.RETRY_WAIT.value]))
            .where(ParentJob.status == JobStatus.CANCELLED.value)
            .with_for_update(skip_locked=True)
        )
        cancelled_children = (await session.execute(stmt_cancelled)).scalars().all()
        for child in cancelled_children:
            child.status = JobStatus.CANCELLED.value
            child.last_error_code = "dependency_cancelled"
            child.last_error_message = "Parent job was cancelled"
            child.finished_at = now
            child.updated_at = now
            count += 1

        if count > 0:
            await session.flush()
        return count
