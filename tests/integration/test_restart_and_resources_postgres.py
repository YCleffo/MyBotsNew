"""Durable restart and resource isolation checks on real PostgreSQL workers."""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import Mapping

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from mybots.db.models.jobs import JobRow
from mybots.db.models.telegram import TelegramUpdateRow
from mybots.db.repositories.jobs import JobRepositoryImpl
from mybots.jobs.handlers import JobHandlerRegistry
from mybots.jobs.models import JobExecutionContext, JobResourceClass, JobResult
from mybots.jobs.service import JobService
from mybots.jobs.worker import JobWorker
from mybots.sources.access.models import ProfileHealthState, SourceAccessFailureKind
from mybots.sources.access.repository import AuthProfileRepository
from mybots.telegram.models import TelegramUpdate
from mybots.telegram.repository import TelegramUpdateRepository


@pytest.mark.integration
@pytest.mark.asyncio
async def test_pending_inbox_child_job_and_cooldown_survive_new_engine() -> None:
    url = os.getenv("MYBOTS_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Disposable PostgreSQL is required")
    update_id = uuid.uuid4().int % (2**62)
    bot_key = f"restart-{uuid.uuid4().hex}"
    source_key = f"source-{uuid.uuid4().hex}"
    profile_id = uuid.uuid4().hex
    queue = f"restart-{uuid.uuid4().hex}"
    inbox = TelegramUpdateRepository()
    auth = AuthProfileRepository()
    jobs = JobRepositoryImpl()

    first_engine = create_async_engine(url)
    try:
        first_sessions = async_sessionmaker(first_engine, expire_on_commit=False)
        async with first_sessions() as session:
            async with session.begin():
                assert await inbox.accept(
                    session,
                    bot_key,
                    TelegramUpdate(
                        update_id=update_id,
                        message=None,
                        raw={"update_id": update_id},
                    ),
                )
                child, created = await JobService(jobs).enqueue(
                    session,
                    "asset_acquisition",
                    JobResourceClass.NETWORK,
                    f"restart-child-{uuid.uuid4().hex}",
                    {"asset_id": str(uuid.uuid4())},
                )
                assert created
                child_row = await session.get(JobRow, child.id)
                assert child_row is not None
                child_row.queue_name = queue
                await auth.record_failure(
                    session,
                    source_key,
                    profile_id,
                    SourceAccessFailureKind.RATE_LIMITED,
                    300,
                )
    finally:
        await first_engine.dispose()

    # A new engine/pool has no process-local inbox, job, or auth state.
    second_engine = create_async_engine(url)
    try:
        second_sessions = async_sessionmaker(second_engine, expire_on_commit=False)
        async with second_sessions() as session:
            assert await inbox.offset(session, bot_key) == update_id
            update_row = await session.get(TelegramUpdateRow, update_id)
            assert update_row is not None
            assert update_row.status == "received"
            assert update_row.raw_payload == {"update_id": update_id}
            health = await auth.get_health_map(session, source_key)
            assert health[profile_id].state == ProfileHealthState.COOLDOWN
            assert health[profile_id].cooldown_until is not None
        async with second_sessions() as session:
            async with session.begin():
                claimed = await jobs.claim_next_job(
                    session,
                    worker_id="after-restart",
                    lease_seconds=60,
                    allowed_job_types={"asset_acquisition"},
                    resource_classes=[JobResourceClass.NETWORK],
                    queue_name=queue,
                )
                assert claimed is not None and claimed[0].id == child.id
    finally:
        await second_engine.dispose()


class _BlockingNetworkHandler:
    def __init__(self, job_type: str) -> None:
        self.job_type = job_type
        self.release = asyncio.Event()
        self.two_started = asyncio.Event()
        self.all_finished = asyncio.Event()
        self.active = 0
        self.max_active = 0
        self.finished = 0

    async def execute(
        self, context: JobExecutionContext, payload: Mapping[str, object]
    ) -> JobResult:
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        if self.active == 2:
            self.two_started.set()
        try:
            await self.release.wait()
        finally:
            self.active -= 1
        self.finished += 1
        if self.finished == 3:
            self.all_finished.set()
        return JobResult(success=True)


class _TelegramProbeHandler:
    def __init__(self, job_type: str) -> None:
        self.job_type = job_type
        self.finished = asyncio.Event()

    async def execute(
        self, context: JobExecutionContext, payload: Mapping[str, object]
    ) -> JobResult:
        self.finished.set()
        return JobResult(success=True)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_real_workers_bound_network_fanout_without_blocking_telegram() -> None:
    url = os.getenv("MYBOTS_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Disposable PostgreSQL is required")
    engine = create_async_engine(url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    repository = JobRepositoryImpl()
    service = JobService(repository)
    suffix = uuid.uuid4().hex
    network_handler = _BlockingNetworkHandler(f"network_probe_{suffix}")
    telegram_handler = _TelegramProbeHandler(f"telegram_probe_{suffix}")
    network_registry = JobHandlerRegistry()
    network_registry.register(network_handler)
    network_registry.freeze()
    telegram_registry = JobHandlerRegistry()
    telegram_registry.register(telegram_handler)
    telegram_registry.freeze()
    network_worker = JobWorker(
        sessions,
        repository,
        network_registry,
        worker_id=f"network-{suffix}",
        max_concurrency=2,
        poll_interval_seconds=0.01,
        resource_classes=[JobResourceClass.NETWORK],
    )
    telegram_worker = JobWorker(
        sessions,
        repository,
        telegram_registry,
        worker_id=f"telegram-{suffix}",
        max_concurrency=1,
        poll_interval_seconds=0.01,
        resource_classes=[JobResourceClass.TELEGRAM],
    )
    try:
        async with sessions() as session:
            async with session.begin():
                for index in range(3):
                    await service.enqueue(
                        session,
                        network_handler.job_type,
                        JobResourceClass.NETWORK,
                        f"network-{suffix}-{index}",
                        {"index": index},
                    )
                await service.enqueue(
                    session,
                    telegram_handler.job_type,
                    JobResourceClass.TELEGRAM,
                    f"telegram-{suffix}",
                    {},
                )
        await network_worker.start()
        await telegram_worker.start()
        await asyncio.wait_for(network_handler.two_started.wait(), timeout=10)
        await asyncio.wait_for(telegram_handler.finished.wait(), timeout=10)
        assert network_handler.max_active == 2
        assert network_handler.finished == 0
        network_handler.release.set()
        await asyncio.wait_for(network_handler.all_finished.wait(), timeout=10)
        assert network_handler.max_active == 2
    finally:
        network_handler.release.set()
        await network_worker.stop(timeout_seconds=5)
        await telegram_worker.stop(timeout_seconds=5)
        await engine.dispose()
