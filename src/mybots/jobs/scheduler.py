"""Periodic scheduler for queue housekeeping, lease recovery, and retry delays."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mybots.storage.service import StorageService
from mybots.storage.transient import release_transient

if TYPE_CHECKING:
    from mybots.delivery.reconciler import DeliveryReconciler
    from mybots.jobs.service import JobService
    from mybots.jobs.terminal import JobTerminalReconciler

log = structlog.get_logger(__name__)


class JobScheduler:
    """Runs periodic background maintenance tasks (e.g. lease recovery)."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        job_service: JobService,
        recovery_interval_seconds: float = 30.0,
        delivery_reconciler: DeliveryReconciler | None = None,
        terminal_reconciler: JobTerminalReconciler | None = None,
        storage: StorageService | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._service = job_service
        self._interval = recovery_interval_seconds
        self._delivery_reconciler = delivery_reconciler
        self._terminal_reconciler = terminal_reconciler
        self._storage = storage
        self._task: asyncio.Task[None] | None = None
        self._running = False
        self._stop_event = asyncio.Event()

    async def start(self) -> None:
        """Start the background maintenance loop."""
        if self._running:
            return
        self._running = True
        self._stop_event.clear()
        self._task = asyncio.create_task(self._loop(), name="job-scheduler-loop")
        log.info("job_scheduler_started", interval=self._interval)

    async def stop(self) -> None:
        """Gracefully stop the background maintenance loop."""
        self._running = False
        self._stop_event.set()
        if self._task and not self._task.done():
            try:
                await asyncio.wait_for(self._task, timeout=10.0)
            except TimeoutError:
                self._task.cancel()
                try:
                    await self._task
                except asyncio.CancelledError:
                    pass
            except asyncio.CancelledError:
                pass
        log.info("job_scheduler_stopped")

    async def _loop(self) -> None:
        while self._running:
            try:
                async with self._session_factory() as session:
                    async with session.begin():
                        await self._service.reclaim_expired_leases(session)
                        await self._service.propagate_dependency_failures(session)
                        if self._terminal_reconciler is not None:
                            await self._terminal_reconciler.reconcile(session)
                        if self._delivery_reconciler is not None:
                            await self._delivery_reconciler.reconcile(session)
                if self._storage and self._storage.transient_root.exists():
                    await release_transient(self._session_factory, self._storage)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                log.exception("job_scheduler_maintenance_error", error=str(exc))

            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self._interval)
            except TimeoutError:
                pass
            except asyncio.CancelledError:
                break
