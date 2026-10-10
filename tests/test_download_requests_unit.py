"""Unit tests for Jobs Engine models, retry policy, handlers registry, and payload validation."""

from __future__ import annotations

from collections.abc import Mapping
from math import isclose
from typing import Any, cast

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from mybots.jobs.errors import (
    DuplicateHandlerError,
    InvalidJobPayloadError,
    UnknownJobTypeError,
)
from mybots.jobs.handlers import JobHandlerRegistry
from mybots.jobs.models import (
    Job,
    JobExecutionContext,
    JobResourceClass,
    JobResult,
    JobStatus,
)
from mybots.jobs.repository import JobRepository
from mybots.jobs.retry import calculate_retry_delay
from mybots.jobs.service import JobService


class DummyJobHandler:
    def __init__(self, job_type: str = "test_job") -> None:
        self._type = job_type

    @property
    def job_type(self) -> str:
        return self._type

    async def execute(self, context: JobExecutionContext, payload: Mapping[str, Any]) -> JobResult:
        return JobResult(success=True, data={"processed": True})


# ─── Retry Calculation Tests ─────────────────────────────────────────────────


def test_calculate_retry_delay_exponential_growth() -> None:
    # Zero jitter (r = 0.5 yields jitter_fraction = 0)
    d1 = calculate_retry_delay(attempt_no=1, base_delay_seconds=2.0, random_fn=lambda: 0.5)
    d2 = calculate_retry_delay(attempt_no=2, base_delay_seconds=2.0, random_fn=lambda: 0.5)
    d3 = calculate_retry_delay(attempt_no=3, base_delay_seconds=2.0, random_fn=lambda: 0.5)

    assert d1 == 2.0
    assert d2 == 4.0
    assert d3 == 8.0


def test_calculate_retry_delay_bounds() -> None:
    # Maximum ceiling test
    d_huge = calculate_retry_delay(
        attempt_no=20,
        base_delay_seconds=2.0,
        max_delay_seconds=60.0,
        jitter_factor=0.0,
        random_fn=lambda: 0.5,
    )
    assert d_huge == 60.0

    # Minimum floor test
    d_zero = calculate_retry_delay(
        attempt_no=0,
        base_delay_seconds=0.1,
        random_fn=lambda: 0.0,
    )
    assert d_zero >= 0.5


def test_calculate_retry_delay_jitter_range() -> None:
    # r=1.0 gives max positive jitter (+25%)
    d_high = calculate_retry_delay(
        attempt_no=1,
        base_delay_seconds=10.0,
        jitter_factor=0.25,
        random_fn=lambda: 1.0,
    )
    # r=0.0 gives max negative jitter (-25%)
    d_low = calculate_retry_delay(
        attempt_no=1,
        base_delay_seconds=10.0,
        jitter_factor=0.25,
        random_fn=lambda: 0.0,
    )

    assert isclose(d_high, 12.5)
    assert isclose(d_low, 7.5)


# ─── Handler Registry Tests ──────────────────────────────────────────────────


def test_handler_registry_registration_and_lookup() -> None:
    registry = JobHandlerRegistry()
    handler = DummyJobHandler("transcode")
    registry.register(handler)

    assert registry.get("transcode") is handler
    assert registry.require("transcode") is handler
    assert "transcode" in registry.registered_types


def test_handler_registry_duplicate_rejection() -> None:
    registry = JobHandlerRegistry()
    h1 = DummyJobHandler("extract")
    h2 = DummyJobHandler("extract")
    registry.register(h1)

    with pytest.raises(DuplicateHandlerError):
        registry.register(h2)


def test_handler_registry_unknown_type_error() -> None:
    registry = JobHandlerRegistry()
    with pytest.raises(UnknownJobTypeError):
        registry.require("non_existent_job_type")


def test_handler_registry_freeze() -> None:
    registry = JobHandlerRegistry()
    registry.freeze()
    with pytest.raises(RuntimeError, match="frozen"):
        registry.register(DummyJobHandler("test"))


# ─── JobService Payload Validation Tests ─────────────────────────────────────


class MockJobRepository:
    def __init__(self) -> None:
        self.jobs: dict[Any, Job] = {}

    async def enqueue(
        self, session: Any, job: Job, depends_on_job_ids: Any = None
    ) -> tuple[Job, bool]:
        self.jobs[job.id] = job
        return job, True


@pytest.mark.asyncio
async def test_job_service_enqueue_valid_payload() -> None:
    repo = cast(JobRepository, MockJobRepository())
    service = JobService(repository=repo)
    session = cast(AsyncSession, None)

    job, created = await service.enqueue(
        session=session,
        job_type="test",
        resource_class=JobResourceClass.CPU,
        idempotency_key="idemp_1",
        payload={"url": "https://example.com", "step": 1},
    )
    assert created is True
    assert job.status == JobStatus.PENDING
    assert job.payload["step"] == 1


@pytest.mark.asyncio
async def test_job_service_rejects_non_serializable_payload() -> None:
    repo = cast(JobRepository, MockJobRepository())
    service = JobService(repository=repo)
    session = cast(AsyncSession, None)

    with pytest.raises(InvalidJobPayloadError, match="JSON serializable"):
        await service.enqueue(
            session=session,
            job_type="test",
            resource_class=JobResourceClass.CPU,
            idempotency_key="idemp_2",
            payload={"unserializable": object()},
        )


@pytest.mark.asyncio
async def test_job_service_rejects_oversized_payload() -> None:
    repo = cast(JobRepository, MockJobRepository())
    service = JobService(repository=repo)
    session = cast(AsyncSession, None)

    huge_payload = {"data": "x" * (70 * 1024)}  # 70 KB > 64 KB limit
    with pytest.raises(InvalidJobPayloadError, match="exceeds limit"):
        await service.enqueue(
            session=session,
            job_type="test",
            resource_class=JobResourceClass.CPU,
            idempotency_key="idemp_3",
            payload=huge_payload,
        )
