"""Bootstrap and runtime wiring for MyBots."""

from __future__ import annotations

import asyncio
import signal
from contextlib import AsyncExitStack
from dataclasses import dataclass

import structlog
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from mybots.access.service import AccessService
from mybots.config import AppSettings, load_settings
from mybots.db.engine import create_engine
from mybots.db.health import (
    EXPECTED_ALEMBIC_REVISION,
    check_database,
    require_expected_schema,
)
from mybots.db.repositories.access import AccessRepositoryImpl
from mybots.db.repositories.delivery import DeliveryRepositoryImpl
from mybots.db.repositories.downloads import DownloadRepositoryImpl
from mybots.db.repositories.jobs import JobRepositoryImpl
from mybots.db.repositories.sources import SourceRepositoryImpl
from mybots.delivery.handler import DeliveryJobHandler
from mybots.delivery.reconciler import DeliveryReconciler
from mybots.delivery.service import DeliveryService
from mybots.downloads.handler import DownloadJobHandler
from mybots.downloads.service import DownloadRequestService
from mybots.jobs.handlers import JobHandlerRegistry
from mybots.jobs.models import JobResourceClass
from mybots.jobs.scheduler import JobScheduler
from mybots.jobs.service import JobService
from mybots.jobs.terminal import JobTerminalReconciler
from mybots.jobs.worker import JobWorker
from mybots.logging import configure_logging
from mybots.media.probe import MediaProbe
from mybots.media.repository import MediaRepository
from mybots.media.service import MediaService
from mybots.sources.backends.yt_dlp import YtDlpFetchBackend, YtDlpRunner
from mybots.sources.fetch import FetchBackendRegistry, SafeHttpFetchBackend
from mybots.sources.generic_web import GenericWebAdapter
from mybots.sources.registry import SourceRegistry
from mybots.sources.youtube.adapter import YouTubeAdapter
from mybots.storage.http import SafeHttpClient
from mybots.storage.service import StorageService
from mybots.telegram.cleanup import TelegramCleanupJobHandler
from mybots.telegram.client import TelegramBotApiClient
from mybots.telegram.delivery import TelegramDeliveryPlanner
from mybots.telegram.gateway import TelegramGateway
from mybots.telegram.processor import TelegramUpdateJobHandler
from mybots.telegram.router import TelegramUpdateRouter

log = structlog.get_logger(__name__)


@dataclass(slots=True)
class Runtime:
    settings: AppSettings
    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]
    source_registry: SourceRegistry
    fetch_backend_registry: FetchBackendRegistry
    access_service: AccessService
    download_service: DownloadRequestService
    delivery_service: DeliveryService
    job_service: JobService
    job_scheduler: JobScheduler
    job_worker: JobWorker
    job_workers: list[JobWorker]
    _exit_stack: AsyncExitStack

    @classmethod
    async def create(cls) -> Runtime:
        stack = AsyncExitStack()
        try:
            settings = load_settings()
            configure_logging(settings.runtime.log_level)
            engine = create_engine(settings.postgres)
            stack.push_async_callback(engine.dispose)

            await check_database(engine)
            await require_expected_schema(engine)

            session_factory = async_sessionmaker(engine, expire_on_commit=False)

            # Repositories
            access_repo = AccessRepositoryImpl()
            source_repo = SourceRepositoryImpl()
            job_repo = JobRepositoryImpl()
            download_repo = DownloadRepositoryImpl()
            delivery_repo = DeliveryRepositoryImpl()

            # Registries
            safe_http_client = SafeHttpClient(
                max_bytes=settings.downloads.generic_web_max_asset_bytes
            )
            source_registry = SourceRegistry()
            yt_dlp_runner = YtDlpRunner(
                metadata_timeout=settings.youtube.metadata_timeout_seconds,
                download_timeout=settings.youtube.download_timeout_seconds,
                cookies_file=settings.youtube.cookies_file,
                js_runtime=settings.youtube.js_runtime,
            )
            source_registry.register(YouTubeAdapter(yt_dlp_runner, settings.youtube))
            source_registry.register(
                GenericWebAdapter(
                    max_items=settings.downloads.generic_web_max_resolved_items,
                    http_client=safe_http_client,
                    max_html_bytes=settings.downloads.generic_web_max_html_bytes,
                    max_asset_bytes=settings.downloads.generic_web_max_asset_bytes,
                    max_total_bytes=settings.downloads.generic_web_max_total_bytes_per_item,
                )
            )
            source_registry.freeze()

            fetch_backend_registry = FetchBackendRegistry()
            fetch_backend_registry.register(SafeHttpFetchBackend(safe_http_client))
            fetch_backend_registry.register(YtDlpFetchBackend(yt_dlp_runner))
            fetch_backend_registry.freeze()

            media_service = MediaService(MediaRepository())
            # Services
            access_service = AccessService(repository=access_repo)
            job_service = JobService(repository=job_repo)
            download_service = DownloadRequestService(
                repository=download_repo,
                source_registry=source_registry,
                source_repository=source_repo,
                job_service=job_service,
                max_items_per_request=settings.downloads.max_items_per_request,
                max_raw_input_length=settings.downloads.max_raw_input_length,
                max_url_length=settings.downloads.max_url_length,
            )
            delivery_service = DeliveryService(delivery_repo)
            terminal_reconciler = JobTerminalReconciler(download_service, delivery_repo)
            storage_service = StorageService(settings.media.root, settings.media.temp_root)

            job_handler_registry = JobHandlerRegistry()
            job_handler_registry.register(
                DownloadJobHandler(
                    session_factory,
                    download_service,
                    source_registry,
                    source_repo,
                    media_service,
                    storage_service,
                    fetch_backend_registry,
                    MediaProbe(settings.media.ffprobe_bin),
                    max_total_bytes_per_item=settings.downloads.generic_web_max_total_bytes_per_item,
                )
            )
            delivery_reconciler = None
            token = settings.telegram.bot_token
            if token is not None and token.get_secret_value():
                telegram_gateway = TelegramGateway(
                    TelegramBotApiClient(
                        base_url=settings.telegram.bot_api_base_url,
                        token=token,
                        timeout_seconds=settings.telegram.request_timeout_seconds,
                    )
                )
                stack.push_async_callback(telegram_gateway.close)
                job_handler_registry.register(
                    TelegramUpdateJobHandler(
                        TelegramUpdateRouter(
                            session_factory=session_factory,
                            gateway=telegram_gateway,
                            download_service=download_service,
                            job_service=job_service,
                            delivery_service=delivery_service,
                            storage=storage_service,
                        )
                    )
                )
                job_handler_registry.register(TelegramCleanupJobHandler(telegram_gateway))
                job_handler_registry.register(
                    DeliveryJobHandler(
                        session_factory,
                        delivery_repo,
                        telegram_gateway,
                        storage_service,
                        TelegramDeliveryPlanner(
                            max_upload_bytes=settings.telegram.max_upload_bytes
                        ),
                    )
                )
                delivery_reconciler = DeliveryReconciler(delivery_repo, job_service)
                download_service.set_delivery_reconciler(delivery_reconciler)
            job_handler_registry.freeze()

            # Background worker and scheduler
            job_scheduler = JobScheduler(
                session_factory=session_factory,
                job_service=job_service,
                delivery_reconciler=delivery_reconciler,
                terminal_reconciler=terminal_reconciler,
            )
            await job_scheduler.start()
            stack.push_async_callback(job_scheduler.stop)

            telegram_worker = JobWorker(
                session_factory=session_factory,
                repository=job_repo,
                handler_registry=job_handler_registry,
                worker_id=f"{settings.jobs.worker_id}-telegram",
                max_concurrency=settings.jobs.max_concurrency,
                lease_seconds=settings.jobs.lease_seconds,
                heartbeat_seconds=settings.jobs.heartbeat_seconds,
                poll_interval_seconds=settings.jobs.poll_interval_seconds,
                per_user_concurrency=settings.jobs.per_user_concurrency,
                resource_classes=[JobResourceClass.TELEGRAM],
                terminal_observer=terminal_reconciler,
            )
            network_worker = JobWorker(
                session_factory=session_factory,
                repository=job_repo,
                handler_registry=job_handler_registry,
                worker_id=f"{settings.jobs.worker_id}-network",
                max_concurrency=settings.jobs.max_concurrency,
                lease_seconds=settings.jobs.lease_seconds,
                heartbeat_seconds=settings.jobs.heartbeat_seconds,
                poll_interval_seconds=settings.jobs.poll_interval_seconds,
                per_user_concurrency=settings.jobs.per_user_concurrency,
                resource_classes=[JobResourceClass.NETWORK],
                terminal_observer=terminal_reconciler,
            )
            compute_worker = JobWorker(
                session_factory=session_factory,
                repository=job_repo,
                handler_registry=job_handler_registry,
                worker_id=f"{settings.jobs.worker_id}-compute",
                max_concurrency=settings.jobs.max_concurrency,
                lease_seconds=settings.jobs.lease_seconds,
                heartbeat_seconds=settings.jobs.heartbeat_seconds,
                poll_interval_seconds=settings.jobs.poll_interval_seconds,
                per_user_concurrency=settings.jobs.per_user_concurrency,
                resource_classes=[JobResourceClass.IO, JobResourceClass.CPU, JobResourceClass.GPU],
                terminal_observer=terminal_reconciler,
            )

            job_workers = [telegram_worker, network_worker, compute_worker]
            for worker in job_workers:
                await worker.start()
                stack.push_async_callback(worker.stop)

            log.info(
                "runtime_ready",
                postgres="ready",
                schema=EXPECTED_ALEMBIC_REVISION,
                workers=[w.worker_id for w in job_workers],
            )
            return cls(
                settings=settings,
                engine=engine,
                session_factory=session_factory,
                source_registry=source_registry,
                fetch_backend_registry=fetch_backend_registry,
                access_service=access_service,
                download_service=download_service,
                delivery_service=delivery_service,
                job_service=job_service,
                job_scheduler=job_scheduler,
                job_worker=network_worker,
                job_workers=job_workers,
                _exit_stack=stack.pop_all(),
            )
        except Exception:
            await stack.aclose()
            raise

    async def close(self) -> None:
        await self._exit_stack.aclose()
        log.info("runtime_closed")


async def run() -> None:
    runtime = await Runtime.create()
    if not runtime.settings.runtime.run_forever:
        await runtime.close()
        return

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            pass

    try:
        await stop.wait()
    finally:
        await runtime.close()
