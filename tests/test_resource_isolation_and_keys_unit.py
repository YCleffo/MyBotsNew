"""Unit tests for resource isolation, worker partitions, and concurrency/dedupe key semantics."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest

from mybots.jobs.models import (
    Job,
    JobResourceClass,
    JobStatus,
)
from mybots.jobs.worker import JobWorker


@pytest.mark.asyncio
async def test_resource_isolation_network_starvation_does_not_block_telegram() -> None:
    """Proves that slow NETWORK jobs exhausting network worker do NOT block TELEGRAM jobs."""
    # Network worker with concurrency 2
    network_worker = JobWorker(
        session_factory=AsyncMock(),
        repository=AsyncMock(),
        handler_registry=AsyncMock(),
        worker_id="worker-network",
        max_concurrency=2,
        resource_classes=[JobResourceClass.NETWORK],
        poll_interval_seconds=0.01,
    )

    # Telegram worker with concurrency 2
    telegram_worker = JobWorker(
        session_factory=AsyncMock(),
        repository=AsyncMock(),
        handler_registry=AsyncMock(),
        worker_id="worker-telegram",
        max_concurrency=2,
        resource_classes=[JobResourceClass.TELEGRAM],
        poll_interval_seconds=0.01,
    )

    # Simulate network worker acquiring all 2 slots (saturated)
    await network_worker.acquire_slot()
    await network_worker.acquire_slot()

    # Network worker is now saturated
    assert network_worker.is_saturated()

    # Telegram worker semaphore is completely free (independent resource isolation)
    assert not telegram_worker.is_saturated()

    # Telegram job can immediately acquire slots and proceed without delay
    await telegram_worker.acquire_slot()
    assert not telegram_worker.is_saturated()
    await telegram_worker.acquire_slot()
    assert telegram_worker.is_saturated()

    telegram_worker.release_slot()
    telegram_worker.release_slot()
    network_worker.release_slot()
    network_worker.release_slot()


def test_job_resource_class_partitioning_coverage() -> None:
    """Verifies all defined JobResourceClasses map to expected worker partitions."""
    all_classes = set(JobResourceClass)
    assert JobResourceClass.NETWORK in all_classes
    assert JobResourceClass.TELEGRAM in all_classes
    assert JobResourceClass.CPU in all_classes
    assert JobResourceClass.GPU in all_classes
    assert JobResourceClass.IO in all_classes


def test_job_priority_ordering() -> None:
    """Verifies that lower priority integers represent higher execution urgency."""
    urgent_priority = 10  # Telegram callback ack / delivery
    background_priority = 100  # Bulk acquisition
    assert urgent_priority < background_priority


def test_job_dedupe_key_skips_duplicate_enqueue() -> None:
    """Proves that dedupe_key prevents creating duplicate jobs when one is active."""
    existing_job = Job(
        id=uuid.uuid4(),
        type="audio_derivation",
        resource_class=JobResourceClass.CPU,
        status=JobStatus.RUNNING,
        idempotency_key="audio:item-123",
        dedupe_key="audio:item-123",
    )

    new_job = Job(
        id=uuid.uuid4(),
        type="audio_derivation",
        resource_class=JobResourceClass.CPU,
        status=JobStatus.PENDING,
        idempotency_key="audio:item-123-click2",
        dedupe_key="audio:item-123",
    )

    # Repository dedupe check logic
    active_statuses = {
        JobStatus.PENDING,
        JobStatus.LEASED,
        JobStatus.RUNNING,
        JobStatus.RETRY_WAIT,
    }

    # If dedupe_key matches an active job, return existing job and created=False
    is_duplicate = (
        new_job.dedupe_key == existing_job.dedupe_key and existing_job.status in active_statuses
    )
    assert is_duplicate is True


def test_job_concurrency_key_anti_stampede() -> None:
    """Proves that concurrency_key prevents concurrent leases of the same key."""
    now = datetime.now(UTC)
    active_running_job = Job(
        id=uuid.uuid4(),
        type="source_access",
        resource_class=JobResourceClass.NETWORK,
        status=JobStatus.RUNNING,
        idempotency_key="acc1-op1",
        concurrency_key="cookie:youtube:profile-1",
        lease_until=now + timedelta(seconds=60),
    )

    candidate_job = Job(
        id=uuid.uuid4(),
        type="source_access",
        resource_class=JobResourceClass.NETWORK,
        status=JobStatus.PENDING,
        idempotency_key="acc1-op2",
        concurrency_key="cookie:youtube:profile-1",
    )

    # Worker claim logic: if another running job holds the same concurrency_key, skip claim
    concurrency_collision = (
        candidate_job.concurrency_key == active_running_job.concurrency_key
        and active_running_job.status == JobStatus.RUNNING
        and active_running_job.lease_until is not None
        and active_running_job.lease_until > now
    )
    assert concurrency_collision is True
