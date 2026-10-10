"""PostgreSQL integration tests for Durable Jobs Engine concurrency, leasing, dependencies, and retries."""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from mybots.core.errors import IdempotencyConflictError
from mybots.core.ids import new_id
from mybots.db.repositories.jobs import JobRepositoryImpl
from mybots.jobs.errors import StaleLeaseError
from mybots.jobs.models import (
    Job,
    JobResourceClass,
    JobStatus,
)


@pytest.fixture(scope="module")
def db_url() -> str:
    url = os.getenv("MYBOTS_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set MYBOTS_TEST_DATABASE_URL to run PostgreSQL integration tests")
    return url


@pytest.fixture
async def session_factory(db_url: str):
    engine = create_async_engine(db_url)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    yield factory
    await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_job_idempotent_enqueue(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    repo = JobRepositoryImpl()
    idemp_key = f"key_{uuid.uuid4().hex}"
    now = datetime.now(tz=UTC)

    job1 = Job(
        id=new_id(),
        type="test_idemp",
        resource_class=JobResourceClass.CPU,
        status=JobStatus.PENDING,
        idempotency_key=idemp_key,
        payload={"step": 1},
        available_at=now,
        created_at=now,
        updated_at=now,
    )
    job2 = Job(
        id=new_id(),
        type="test_idemp",
        resource_class=JobResourceClass.CPU,
        status=JobStatus.PENDING,
        idempotency_key=idemp_key,
        payload={"step": 1},  # Identical intent
        available_at=now,
        created_at=now,
        updated_at=now,
    )
    job_conflict = Job(
        id=new_id(),
        type="test_idemp",
        resource_class=JobResourceClass.CPU,
        status=JobStatus.PENDING,
        idempotency_key=idemp_key,
        payload={"step": 999},  # Conflicting intent!
        available_at=now,
        created_at=now,
        updated_at=now,
    )

    async with session_factory() as session:
        async with session.begin():
            res1, created1 = await repo.enqueue(session, job1)
            assert created1 is True
            assert res1.id == job1.id

    async with session_factory() as session:
        async with session.begin():
            res2, created2 = await repo.enqueue(session, job2)
            assert created2 is False
            assert res2.id == job1.id

    # Conflicting intent raises IdempotencyConflictError
    async with session_factory() as session:
        async with session.begin():
            with pytest.raises(IdempotencyConflictError, match="conflicting intent"):
                await repo.enqueue(session, job_conflict)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_job_concurrent_claim_and_locking(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    repo = JobRepositoryImpl()
    idemp_key = f"claim_{uuid.uuid4().hex}"
    q_name = f"q_{uuid.uuid4().hex[:8]}"
    now = datetime.now(tz=UTC)

    job = Job(
        id=new_id(),
        type="test_claim",
        queue_name=q_name,
        resource_class=JobResourceClass.CPU,
        status=JobStatus.PENDING,
        idempotency_key=idemp_key,
        payload={"task": 1},
        available_at=now,
        created_at=now,
        updated_at=now,
    )

    async with session_factory() as session:
        async with session.begin():
            await repo.enqueue(session, job)

    # Worker 1 claims job
    async with session_factory() as session1:
        async with session1.begin():
            claimed1 = await repo.claim_next_job(
                session1, worker_id="worker_1", lease_seconds=60, queue_name=q_name
            )
            assert claimed1 is not None
            c_job1, _c_att1 = claimed1
            assert c_job1.id == job.id
            assert c_job1.status == JobStatus.RUNNING

            # Worker 2 attempts claim concurrently; must get None (SKIP LOCKED)
            async with session_factory() as session2:
                async with session2.begin():
                    claimed2 = await repo.claim_next_job(
                        session2, worker_id="worker_2", lease_seconds=60, queue_name=q_name
                    )
                    assert claimed2 is None


@pytest.mark.integration
@pytest.mark.asyncio
async def test_job_dependencies_blocking_and_release(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    repo = JobRepositoryImpl()
    q_name = f"q_{uuid.uuid4().hex[:8]}"
    now = datetime.now(tz=UTC)

    parent_job = Job(
        id=new_id(),
        type="test_parent",
        queue_name=q_name,
        resource_class=JobResourceClass.CPU,
        status=JobStatus.PENDING,
        idempotency_key=f"dep_p_{uuid.uuid4().hex}",
        available_at=now,
        created_at=now,
        updated_at=now,
    )
    child_job = Job(
        id=new_id(),
        type="test_child",
        queue_name=q_name,
        resource_class=JobResourceClass.CPU,
        status=JobStatus.PENDING,
        idempotency_key=f"dep_c_{uuid.uuid4().hex}",
        available_at=now,
        created_at=now,
        updated_at=now,
    )

    async with session_factory() as session:
        async with session.begin():
            await repo.enqueue(session, parent_job)
            await repo.enqueue(session, child_job, depends_on_job_ids=[parent_job.id])

    # Claim parent
    async with session_factory() as session:
        async with session.begin():
            parent_claim = await repo.claim_next_job(session, "worker_p", 60, queue_name=q_name)
            assert parent_claim is not None
            assert parent_claim[0].id == parent_job.id

            # While parent is running, child cannot be claimed
            child_claim = await repo.claim_next_job(session, "worker_c", 60, queue_name=q_name)
            assert child_claim is None

            # Complete parent
            assert parent_claim[1].lease_token is not None
            await repo.complete(session, parent_job.id, parent_claim[1].lease_token, {"done": True})

    # After parent is completed, child becomes claimable
    async with session_factory() as session:
        async with session.begin():
            child_claim = await repo.claim_next_job(session, "worker_c", 60, queue_name=q_name)
            assert child_claim is not None
            assert child_claim[0].id == child_job.id


@pytest.mark.integration
@pytest.mark.asyncio
async def test_stale_lease_holder_rejected(
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    repo = JobRepositoryImpl()
    q_name = f"q_{uuid.uuid4().hex[:8]}"
    now = datetime.now(tz=UTC)

    job = Job(
        id=new_id(),
        type="test_stale",
        queue_name=q_name,
        resource_class=JobResourceClass.CPU,
        status=JobStatus.PENDING,
        idempotency_key=f"stale_{uuid.uuid4().hex}",
        available_at=now,
        created_at=now,
        updated_at=now,
    )

    async with session_factory() as session:
        async with session.begin():
            await repo.enqueue(session, job)
            claimed = await repo.claim_next_job(
                session, "worker_old", 1, queue_name=q_name
            )  # 1 sec lease
            assert claimed is not None
            old_token = claimed[1].lease_token
            assert old_token is not None

        # Manually expire lease in DB
        async with session.begin():
            from mybots.db.models.jobs import JobRow

            j_row = await session.get(JobRow, job.id)
            assert j_row is not None
            j_row.lease_until = now - timedelta(seconds=10)

        # Reclaim expired lease
        async with session.begin():
            reclaimed = await repo.reclaim_expired_leases(session, queue_name=q_name)
            assert reclaimed == 1

        # Old worker attempts to complete job with old token -> must raise StaleLeaseError
        async with session.begin():
            with pytest.raises(StaleLeaseError):
                await repo.complete(session, job.id, old_token, {"data": 123})
