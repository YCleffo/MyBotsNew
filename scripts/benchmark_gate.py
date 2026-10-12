"""Measure local database path latency on an already migrated disposable database."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import tempfile
import time
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from tests.integration.test_media_pipeline_e2e import PNG, Pipeline

from mybots.db.models.delivery import DeliveryRow
from mybots.db.models.downloads import DownloadRequestRow
from mybots.db.models.jobs import JobRow
from mybots.db.models.media import MediaAssetRow, MediaOriginRow
from mybots.db.models.telegram import TelegramActionTokenRow
from mybots.db.repositories.delivery import DeliveryRepositoryImpl
from mybots.db.repositories.jobs import JobRepositoryImpl
from mybots.delivery.reconciler import DeliveryReconciler
from mybots.jobs.handlers import JobHandlerRegistry
from mybots.jobs.models import JobExecutionContext, JobResourceClass, JobResult
from mybots.jobs.service import JobService
from mybots.jobs.worker import JobWorker
from mybots.telegram.models import TelegramUpdate
from mybots.telegram.repository import TelegramUpdateRepository


def p95(values: list[float]) -> float:
    ordered = sorted(values)
    return round(ordered[math.ceil(len(ordered) * 0.95) - 1], 2)


class BenchmarkHandler:
    job_type = "gate_latency_probe"

    def __init__(self) -> None:
        self.started: asyncio.Queue[float] = asyncio.Queue()

    async def execute(
        self, context: JobExecutionContext, payload: Mapping[str, object]
    ) -> JobResult:
        self.started.put_nowait(time.perf_counter())
        return JobResult(True)


async def measure_inbox(sessions: async_sessionmaker[AsyncSession]) -> list[float]:
    repo = TelegramUpdateRepository()
    values: list[float] = []
    base = int(time.time() * 1_000_000)
    for index in range(60):
        update_id = base + index
        update = TelegramUpdate(update_id, None, {"update_id": update_id})
        started = time.perf_counter()
        async with sessions() as session:
            async with session.begin():
                if not await repo.accept(session, "gate-benchmark", update):
                    raise RuntimeError("Benchmark inbox update was not accepted")
        values.append((time.perf_counter() - started) * 1000)
    return values


async def measure_claim(sessions: async_sessionmaker[AsyncSession]) -> list[float]:
    handler = BenchmarkHandler()
    registry = JobHandlerRegistry()
    registry.register(handler)
    registry.freeze()
    repo = JobRepositoryImpl()
    service = JobService(repo)
    worker = JobWorker(
        sessions,
        repo,
        registry,
        worker_id="gate-latency-worker",
        max_concurrency=1,
        poll_interval_seconds=0.01,
        resource_classes=[JobResourceClass.IO],
    )
    values: list[float] = []
    await worker.start()
    try:
        for _ in range(40):
            async with sessions() as session:
                async with session.begin():
                    await service.enqueue(
                        session,
                        handler.job_type,
                        JobResourceClass.IO,
                        uuid.uuid4().hex,
                        {},
                    )
            queued_at = time.perf_counter()
            claimed_at = await asyncio.wait_for(handler.started.get(), timeout=5)
            values.append((claimed_at - queued_at) * 1000)
    finally:
        await worker.stop()
    return values


async def measure_callback(sessions: async_sessionmaker[AsyncSession]) -> list[float]:
    token = uuid.uuid4().hex
    async with sessions() as session:
        async with session.begin():
            session.add(
                TelegramActionTokenRow(
                    id=uuid.uuid4(),
                    token=token,
                    action_kind="description",
                    telegram_user_id=123,
                    chat_id=123,
                    created_at=datetime.now(UTC),
                    expires_at=datetime.now(UTC) + timedelta(hours=1),
                )
            )
    values: list[float] = []
    for _ in range(60):
        started = time.perf_counter()
        async with sessions() as session:
            row = (
                await session.execute(
                    select(TelegramActionTokenRow).where(
                        TelegramActionTokenRow.token == token,
                        TelegramActionTokenRow.expires_at > datetime.now(UTC),
                    )
                )
            ).scalar_one()
            if row.telegram_user_id != 123 or row.chat_id != 123:
                raise RuntimeError("Benchmark callback ownership validation failed")
        values.append((time.perf_counter() - started) * 1000)
    return values


async def measure_delivery(sessions: async_sessionmaker[AsyncSession]) -> list[float]:
    values: list[float] = []
    with tempfile.TemporaryDirectory(prefix="mybots-gate-benchmark-") as directory:
        for index in range(20):

            def respond(_request: httpx.Request) -> httpx.Response:
                return httpx.Response(200, headers={"content-type": "image/png"}, content=PNG)

            pipeline = Pipeline(
                sessions, Path(directory) / str(index), respond, durable_fanout=True
            )
            pipeline.downloads.set_delivery_reconciler(
                DeliveryReconciler(DeliveryRepositoryImpl(), pipeline.job_service)
            )
            request_id, _ = await pipeline.create(
                f"https://media.example/gate-{uuid.uuid4().hex}.png"
            )
            async with sessions() as session:
                async with session.begin():
                    request = await session.get(DownloadRequestRow, request_id)
                    if request is None:
                        raise RuntimeError("Benchmark request was not persisted")
                    await DeliveryRepositoryImpl().create_intent(
                        session,
                        user_id=request.user_id,
                        chat_id=None,
                        telegram_chat_id=123,
                        reply_to_message_id=None,
                        message_thread_id=None,
                        download_request_id=request_id,
                    )
            await pipeline.run_one()
            await pipeline.run_one_asset()
            async with sessions() as session:
                available_at = await session.scalar(
                    select(MediaAssetRow.available_at)
                    .join(
                        MediaOriginRow, MediaOriginRow.media_item_id == MediaAssetRow.media_item_id
                    )
                    .where(
                        MediaOriginRow.request_item_id.in_(
                            select(JobRow.request_item_id).where(
                                JobRow.request_id == request_id,
                                JobRow.type == "asset_acquisition",
                            )
                        )
                    )
                )
                delivery_job = (
                    await session.execute(
                        select(JobRow)
                        .join(DeliveryRow, DeliveryRow.job_id == JobRow.id)
                        .where(DeliveryRow.download_request_id == request_id)
                    )
                ).scalar_one_or_none()
                if available_at is None or delivery_job is None:
                    raise RuntimeError("Benchmark delivery was not queued after final asset")
                values.append((delivery_job.created_at - available_at).total_seconds() * 1000)
    return values


async def main() -> None:
    structlog.configure(wrapper_class=structlog.make_filtering_bound_logger(logging.WARNING))
    url = os.environ.get("MYBOTS_TEST_DATABASE_URL")
    if not url or "mybots_gate_" not in url:
        raise RuntimeError("Benchmark requires a gate-owned disposable PostgreSQL database")
    engine = create_async_engine(url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        results = {
            "durable_inbox": (await measure_inbox(sessions), 100),
            "enqueue_to_claim": (await measure_claim(sessions), 250),
            "callback_db_validation": (await measure_callback(sessions), 100),
            "asset_ready_to_delivery_queued": (await measure_delivery(sessions), 100),
        }
        report = {
            key: {
                "samples": len(samples),
                "p95_ms": p95(samples),
                "target_ms": target,
                "within_target": p95(samples) <= target,
            }
            for key, (samples, target) in results.items()
        }
        print(json.dumps(report, indent=2), flush=True)
        if not all(row["within_target"] for row in report.values()):
            raise RuntimeError("Local latency target exceeded")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
