"""Asyncio worker runtime with bounded concurrency, heartbeat, and graceful shutdown."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

import structlog
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mybots.jobs.errors import (
    CancelledJobError,
    PermanentJobError,
    RetryableJobError,
    StaleLeaseError,
    UnknownJobTypeError,
)
from mybots.jobs.models import (
    Job,
    JobAttempt,
    JobExecutionContext,
    JobResourceClass,
)
from mybots.jobs.retry import calculate_retry_delay

if TYPE_CHECKING:
    from mybots.jobs.handlers import JobHandlerRegistry
    from mybots.jobs.pressure import LoadLimits
    from mybots.jobs.repository import JobRepository
    from mybots.jobs.terminal import JobTerminalObserver

log = structlog.get_logger(__name__)


class JobWorker:
    """Bounded-concurrency worker engine that claims and executes durable jobs."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        repository: JobRepository,
        handler_registry: JobHandlerRegistry,
        worker_id: str = "mybots-worker",
        max_concurrency: int = 4,
        lease_seconds: int = 90,
        heartbeat_seconds: int = 20,
        poll_interval_seconds: float = 0.5,
        per_user_concurrency: int = 2,
        resource_classes: list[JobResourceClass] | None = None,
        terminal_observer: JobTerminalObserver | None = None,
        queue_name: str | None = None,
        job_types: frozenset[str] | None = None,
        load_limits: LoadLimits | None = None,
        record_job: Callable[[async_sessionmaker[AsyncSession], Job], Awaitable[None]]
        | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._repo = repository
        self._registry = handler_registry
        self._worker_id = worker_id
        self._max_concurrency = max_concurrency
        self._lease_seconds = lease_seconds
        self._heartbeat_seconds = heartbeat_seconds
        self._poll_interval = poll_interval_seconds
        self._per_user_concurrency = per_user_concurrency
        self._resource_classes = resource_classes
        self._terminal_observer = terminal_observer
        self._queue_name = queue_name
        self._types = job_types
        self._limits = load_limits
        self._record_job = record_job

        self._running = False
        self._main_task: asyncio.Task[None] | None = None
        self._active_tasks: set[asyncio.Task[None]] = set()
        self._semaphore = asyncio.Semaphore(max_concurrency)
        self._last_database_tick: float | None = None

    @property
    def worker_id(self) -> str:
        return self._worker_id

    @property
    def handler_registry(self) -> JobHandlerRegistry:
        return self._registry

    @property
    def repository(self) -> JobRepository:
        return self._repo

    async def acquire_slot(self) -> None:
        """Acquire a concurrency slot for this worker."""
        await self._semaphore.acquire()

    def release_slot(self) -> None:
        """Release an acquired concurrency slot."""
        self._semaphore.release()

    def is_saturated(self) -> bool:
        """True when all worker concurrency slots are occupied."""
        return self._semaphore.locked()

    def is_ready(self) -> bool:
        freshness_limit = max(self._poll_interval, self._heartbeat_seconds) * 3 + 5
        return (
            self._main_task is not None
            and not self._main_task.done()
            and self._last_database_tick is not None
            and time.monotonic() - self._last_database_tick <= freshness_limit
        )

    async def start(self) -> None:
        """Start the worker claim loop."""
        if self._running:
            return
        self._running = True
        self._main_task = asyncio.create_task(self._run_loop(), name=f"worker-{self._worker_id}")
        log.info(
            "job_worker_started",
            worker_id=self._worker_id,
            max_concurrency=self._max_concurrency,
        )

    async def stop(self, timeout_seconds: float = 30.0) -> None:
        """Gracefully stop claiming and allow active jobs to finish up to timeout."""
        self._running = False
        if self._main_task and not self._main_task.done():
            try:
                await asyncio.wait_for(self._main_task, timeout=10.0)
            except TimeoutError:
                self._main_task.cancel()
                try:
                    await self._main_task
                except asyncio.CancelledError:
                    pass
            except asyncio.CancelledError:
                pass

        # Wait for active job executions
        if self._active_tasks:
            log.info(
                "job_worker_waiting_active_tasks",
                active_count=len(self._active_tasks),
                timeout=timeout_seconds,
            )
            _done, pending = await asyncio.wait(self._active_tasks, timeout=timeout_seconds)
            for t in pending:
                t.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        log.info("job_worker_stopped", worker_id=self._worker_id)

    async def _run_loop(self) -> None:
        while self._running:
            try:
                await self._semaphore.acquire()
                if not self._running:
                    self._semaphore.release()
                    break

                if self._limits and len(self._active_tasks) >= self._limits.limit(
                    self._max_concurrency
                ):
                    self._semaphore.release()
                    await asyncio.wait(
                        self._active_tasks,
                        timeout=self._poll_interval,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    continue

                registered_types = self._registry.registered_types
                if self._types is not None:
                    registered_types = registered_types.intersection(self._types)
                if not registered_types:
                    self._semaphore.release()
                    await asyncio.sleep(self._poll_interval)
                    continue

                # Step 1: Claim job inside short transaction
                claimed: tuple[Job, JobAttempt] | None = None
                try:
                    async with self._session_factory() as session:
                        async with session.begin():
                            claimed = await self._repo.claim_next_job(
                                session=session,
                                worker_id=self._worker_id,
                                lease_seconds=self._lease_seconds,
                                allowed_job_types=registered_types,
                                resource_classes=self._resource_classes,
                                queue_name=self._queue_name,
                                per_user_concurrency=self._per_user_concurrency,
                            )
                    self._last_database_tick = time.monotonic()
                except Exception as exc:
                    log.exception("job_claim_failed", error=str(exc))
                    self._semaphore.release()
                    await asyncio.sleep(self._poll_interval)
                    continue

                if claimed is None:
                    # Queue is empty or concurrency limit reached
                    self._semaphore.release()
                    await asyncio.sleep(self._poll_interval)
                    continue

                job, attempt = claimed
                # Step 2: Spawn execution task outside the claim transaction
                task = asyncio.create_task(
                    self._execute_with_semaphore(job, attempt),
                    name=f"job-{job.id}",
                )
                self._active_tasks.add(task)
                task.add_done_callback(self._active_tasks.discard)

            except asyncio.CancelledError:
                break
            except Exception as exc:
                log.exception("job_worker_loop_error", error=str(exc))
                await asyncio.sleep(self._poll_interval)

    async def _execute_with_semaphore(self, job: Job, attempt: JobAttempt) -> None:
        try:
            await self._run_job(job, attempt)
        finally:
            self._semaphore.release()

    async def run_job(self, job: Job, attempt: JobAttempt) -> None:
        """Execute a single claimed job directly (useful for testing and deterministic dispatch)."""
        await self._run_job(job, attempt)

    async def _run_job(self, job: Job, attempt: JobAttempt) -> None:
        lease_token = attempt.lease_token
        if lease_token is None:
            raise ValueError("Claimed job attempt must have a valid lease_token")

        context = JobExecutionContext(
            job=job,
            attempt_no=attempt.attempt_no,
            worker_id=self._worker_id,
            lease_token=lease_token,
        )

        heartbeat_stop_event = asyncio.Event()
        heartbeat_task = asyncio.create_task(
            self._heartbeat_loop(job.id, lease_token, heartbeat_stop_event, context)
        )

        succeeded = False
        try:
            handler = self._registry.require(job.type)
            # E14: Enforce execution timeout if timeout_seconds is set
            if job.timeout_seconds is not None and job.timeout_seconds > 0:
                async with asyncio.timeout(job.timeout_seconds):
                    result = await handler.execute(context, job.payload)
            else:
                result = await handler.execute(context, job.payload)

            if context.is_cancelled:
                # E11: Cancellation requested during execution
                async with self._session_factory() as session:
                    async with session.begin():
                        await self._acknowledge_and_reconcile(session, job.id, lease_token)
                log.info("job_cancelled_acknowledged", job_id=str(job.id))
            elif result.success:
                # Record success in short transaction
                async with self._session_factory() as session:
                    async with session.begin():
                        await self._repo.complete(session, job.id, lease_token, result.data)
                        if self._terminal_observer is not None:
                            await self._terminal_observer.reconcile_job(session, job.id)
                succeeded = True
                log.info("job_succeeded", job_id=str(job.id), job_type=job.type)
            else:
                retry_delay = (
                    calculate_retry_delay(attempt.attempt_no) if result.retryable else None
                )
                async with self._session_factory() as session:
                    async with session.begin():
                        await self._fail_and_reconcile(
                            session=session,
                            job_id=job.id,
                            lease_token=lease_token,
                            error_code=result.error_code or "handler_failure",
                            error_message=result.error_message or "Handler returned success=False",
                            retry_delay_seconds=retry_delay,
                        )

        except TimeoutError:
            log.warning("job_timed_out", job_id=str(job.id), timeout=job.timeout_seconds)
            context.signal_cancel()
            retry_delay = calculate_retry_delay(attempt.attempt_no)
            async with self._session_factory() as session:
                async with session.begin():
                    await self._fail_and_reconcile(
                        session=session,
                        job_id=job.id,
                        lease_token=lease_token,
                        error_code="job_timeout",
                        error_message=f"Job execution timed out after {job.timeout_seconds} seconds.",
                        retry_delay_seconds=retry_delay,
                    )

        except CancelledJobError:
            log.info("job_cancelled_by_handler", job_id=str(job.id))
            async with self._session_factory() as session:
                async with session.begin():
                    await self._acknowledge_and_reconcile(session, job.id, lease_token)

        except RetryableJobError as exc:
            retry_delay = calculate_retry_delay(attempt.attempt_no)
            if exc.retry_after_seconds is not None:
                retry_delay = max(retry_delay, exc.retry_after_seconds)
            log.warning(
                "job_retryable_error", job_id=str(job.id), error=str(exc), delay=retry_delay
            )
            async with self._session_factory() as session:
                async with session.begin():
                    await self._fail_and_reconcile(
                        session=session,
                        job_id=job.id,
                        lease_token=lease_token,
                        error_code=exc.code,
                        error_message=str(exc),
                        retry_delay_seconds=retry_delay,
                    )

        except (PermanentJobError, UnknownJobTypeError) as exc:
            log.error("job_permanent_error", job_id=str(job.id), error=str(exc))
            async with self._session_factory() as session:
                async with session.begin():
                    await self._fail_and_reconcile(
                        session=session,
                        job_id=job.id,
                        lease_token=lease_token,
                        error_code=getattr(exc, "code", "permanent_error"),
                        error_message=str(exc),
                        retry_delay_seconds=None,
                    )

        except StaleLeaseError:
            log.warning("job_stale_lease_detected", job_id=str(job.id))

        except Exception as exc:
            log.error("job_unhandled_exception", job_id=str(job.id), kind=type(exc).__name__)
            async with self._session_factory() as session:
                async with session.begin():
                    await self._fail_and_reconcile(
                        session=session,
                        job_id=job.id,
                        lease_token=lease_token,
                        error_code="unhandled_exception",
                        error_message=type(exc).__name__,
                        retry_delay_seconds=calculate_retry_delay(attempt.attempt_no),
                    )

        finally:
            heartbeat_stop_event.set()
            if not heartbeat_task.done():
                heartbeat_task.cancel()
                try:
                    await heartbeat_task
                except asyncio.CancelledError:
                    pass

        # Plain text replies are covered by the incoming command log.
        media_delivery = job.type == "delivery" and (
            job.request_id
            or any(
                key in job.payload
                for key in ("video_note", "from_chat", "song_update", "library_track")
            )
        )
        if self._record_job and (not succeeded or media_delivery or job.type == "audio_send"):
            await self._record_job(self._session_factory, job)

    async def _fail_and_reconcile(
        self,
        *,
        session: AsyncSession,
        job_id: uuid.UUID,
        lease_token: str,
        error_code: str,
        error_message: str,
        retry_delay_seconds: float | None,
    ) -> None:
        await self._repo.fail(
            session, job_id, lease_token, error_code, error_message, retry_delay_seconds
        )
        if self._terminal_observer is not None:
            await self._terminal_observer.reconcile_job(session, job_id)

    async def _acknowledge_and_reconcile(
        self, session: AsyncSession, job_id: uuid.UUID, lease_token: str
    ) -> None:
        await self._repo.acknowledge_cancel(session, job_id, lease_token)
        if self._terminal_observer is not None:
            await self._terminal_observer.reconcile_job(session, job_id)

    async def _heartbeat_loop(
        self,
        job_id: uuid.UUID,
        lease_token: str,
        stop_event: asyncio.Event,
        context: JobExecutionContext,
    ) -> None:
        """Background heartbeat keeping the lease alive while job is actively running."""
        consecutive_failures = 0
        while not stop_event.is_set():
            try:
                await asyncio.sleep(self._heartbeat_seconds)
                if stop_event.is_set():
                    break
                async with self._session_factory() as session:
                    async with session.begin():
                        cancel_requested = await self._repo.heartbeat(
                            session=session,
                            job_id=job_id,
                            lease_token=lease_token,
                            extension_seconds=self._lease_seconds,
                        )
                self._last_database_tick = time.monotonic()
                consecutive_failures = 0
                if cancel_requested:
                    log.info("heartbeat_detected_cancel_request", job_id=str(job_id))
                    context.signal_cancel()
            except asyncio.CancelledError:
                break
            except StaleLeaseError:
                # E13: Signal cancel to prevent further writing on lost lease
                log.warning("heartbeat_stale_lease", job_id=str(job_id))
                context.signal_cancel()
                break
            except Exception as exc:
                consecutive_failures += 1
                log.warning(
                    "heartbeat_failed",
                    job_id=str(job_id),
                    error=str(exc),
                    consecutive_failures=consecutive_failures,
                )
                if consecutive_failures >= 3:
                    # E13: Signal cancel after repeated failures
                    log.error("heartbeat_lost_too_many_failures", job_id=str(job_id))
                    context.signal_cancel()
                    break
