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
from mybots.db.repositories.users import UserRepository
from mybots.delivery.handler import DeliveryJobHandler
from mybots.delivery.reconciler import DeliveryReconciler
from mybots.delivery.service import DeliveryService
from mybots.downloads.handler import AssetAcquisitionJobHandler, DownloadJobHandler
from mybots.downloads.service import DownloadRequestService
from mybots.jobs.handlers import JobHandlerRegistry
from mybots.jobs.models import JobResourceClass
from mybots.jobs.pressure import LoadLimits
from mybots.jobs.scheduler import JobScheduler
from mybots.jobs.service import JobService
from mybots.jobs.terminal import JobTerminalReconciler
from mybots.jobs.worker import JobWorker
from mybots.journal import journal, record_job
from mybots.logging import configure_logging, set_event_level
from mybots.media.audio_delivery import AudioDeliveryJobHandler
from mybots.media.derivation import AudioDerivationJobHandler
from mybots.media.ffmpeg import FfmpegRunner
from mybots.media.helper import PcCoordinator
from mybots.media.probe import MediaProbe
from mybots.media.repository import MediaRepository
from mybots.media.service import MediaService
from mybots.media.video import VideoEngine
from mybots.media.video_note import VideoNoteEncoder
from mybots.sources.access.material import CookieMaterialProvider
from mybots.sources.access.planner import AuthAttemptPlanner
from mybots.sources.access.pool import CookieProfileRegistry
from mybots.sources.access.repository import AuthProfileRepository
from mybots.sources.access.service import SourceAccessService
from mybots.sources.backends.yt_dlp import YtDlpFetchBackend, YtDlpRunner
from mybots.sources.bookmarks import SERVICES, BookmarkAdapter
from mybots.sources.fetch import FetchBackendRegistry, SafeHttpFetchBackend
from mybots.sources.generic_web import GenericWebAdapter
from mybots.sources.instagram.adapter import InstagramAdapter
from mybots.sources.instagram.extractor import InstagramExtractor
from mybots.sources.instagram.fetch import InstagramFetchBackend
from mybots.sources.music_services import SoundCloudAdapter, SpotifyAdapter
from mybots.sources.open_audio import OpenAudioBackend, YandexMusicAdapter
from mybots.sources.public_video import (
    PUBLIC_VIDEO_SOURCES,
    PublicVideoAdapter,
    PublicVideoFetchBackend,
    PublicVideoResolver,
)
from mybots.sources.registry import SourceRegistry
from mybots.sources.songs import SongCatalog
from mybots.sources.youtube.adapter import YouTubeAdapter
from mybots.sources.youtube.classifier import classify_youtube_error
from mybots.storage.http import SafeHttpClient
from mybots.storage.service import StorageService
from mybots.telegram.buttons import ButtonUpdateHandler
from mybots.telegram.cleanup import TelegramCleanupJobHandler
from mybots.telegram.client import TelegramBotApiClient
from mybots.telegram.delivery import TelegramDeliveryPlanner
from mybots.telegram.gateway import TelegramGateway
from mybots.telegram.processor import TelegramUpdateJobHandler
from mybots.telegram.router import TelegramUpdateRouter
from mybots.workspace.admin import read_policy
from mybots.workspace.requests import Operations
from mybots.workspace.runtime import Workspace
from mybots.workspace.workers import MediaWorker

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
    workspace: Workspace | None = None

    @classmethod
    async def create(cls) -> Runtime:
        stack = AsyncExitStack()
        try:
            settings = load_settings()
            configure_logging(settings.runtime.log_level)
            stack.enter_context(
                journal(settings.runtime.journal_dir, settings.runtime.journal_backups)
            )
            engine = create_engine(settings.postgres)

            async def close_engine() -> None:
                log.info("engine_dispose_started")
                await engine.dispose()
                log.info("engine_dispose_finished")

            stack.push_async_callback(close_engine)

            await check_database(engine)
            await require_expected_schema(engine)

            session_factory = async_sessionmaker(engine, expire_on_commit=False)

            # Repositories
            access_repo = AccessRepositoryImpl()
            source_repo = SourceRepositoryImpl()
            job_repo = JobRepositoryImpl()
            download_repo = DownloadRepositoryImpl()
            delivery_repo = DeliveryRepositoryImpl()

            # Source Access Foundation
            cookie_material = CookieMaterialProvider(
                cookie_root=settings.source_auth.cookie_root,
            )
            auth_profile_repo = AuthProfileRepository()
            cookie_profile_registry = CookieProfileRegistry(
                cookie_root=settings.source_auth.cookie_root,
                material_provider=cookie_material,
                rescan_seconds=settings.source_auth.rescan_seconds,
                max_profiles_per_source=settings.source_auth.max_profiles_per_source,
                max_cookie_file_bytes=settings.source_auth.max_cookie_file_bytes,
                profile_max_concurrency=settings.source_auth.profile_max_concurrency,
                profile_lease_seconds=settings.source_auth.profile_lease_seconds,
                repository=auth_profile_repo,
                session_factory=session_factory,
            )
            auth_planner = AuthAttemptPlanner(settings.source_auth)
            source_access_service = SourceAccessService(
                registry=cookie_profile_registry,
                repository=auth_profile_repo,
                planner=auth_planner,
                session_factory=session_factory,
            )

            # Registries
            safe_http_client = SafeHttpClient(
                max_bytes=settings.downloads.generic_web_max_asset_bytes
            )
            source_registry = SourceRegistry()
            yt_dlp_runner = YtDlpRunner(
                metadata_timeout=settings.youtube.metadata_timeout_seconds,
                download_timeout=settings.youtube.download_timeout_seconds,
                js_runtime=settings.youtube.js_runtime,
            )
            media_limit = min(
                settings.telegram.max_upload_bytes,
                settings.downloads.generic_web_max_asset_bytes,
            )
            for service in SERVICES:
                if service == "yandex_music":
                    source_registry.register(YandexMusicAdapter(safe_http_client, media_limit))
                elif service == "soundcloud":
                    source_registry.register(
                        SoundCloudAdapter(yt_dlp_runner, source_access_service, media_limit)
                    )
                elif service == "spotify":
                    source_registry.register(
                        SpotifyAdapter(
                            safe_http_client, yt_dlp_runner, source_access_service, media_limit
                        )
                    )
                else:
                    source_registry.register(BookmarkAdapter(service))
            source_registry.register(
                YouTubeAdapter(
                    yt_dlp_runner,
                    settings.youtube,
                    access_service=source_access_service,
                    http_client=safe_http_client,
                )
            )
            instagram = InstagramExtractor(
                yt_dlp_runner, source_access_service, min_interval_seconds=2.0
            )
            source_registry.register(InstagramAdapter(instagram, safe_http_client))
            public_resolver = PublicVideoResolver(
                yt_dlp_runner,
                safe_http_client,
                max_asset_bytes=settings.youtube.max_asset_bytes,
                max_total_bytes=settings.youtube.max_total_bytes_per_item,
                access_service=source_access_service,
            )
            for key in PUBLIC_VIDEO_SOURCES:
                source_registry.register(PublicVideoAdapter(key, public_resolver))
            source_registry.register(
                GenericWebAdapter(
                    max_items=settings.downloads.generic_web_max_resolved_items,
                    http_client=safe_http_client,
                    max_html_bytes=settings.downloads.generic_web_max_html_bytes,
                    max_asset_bytes=settings.downloads.generic_web_max_asset_bytes,
                    max_total_bytes=settings.downloads.generic_web_max_total_bytes_per_item,
                    yt_dlp_runner=yt_dlp_runner,
                )
            )
            source_registry.freeze()
            async with session_factory() as session:
                source_registry.report_mismatches(await source_repo.list_all(session))

            telegram_only = settings.runtime.telegram_only
            storage_service = StorageService(
                settings.media.root, settings.media.temp_root, telegram_only=telegram_only
            )
            ffmpeg = FfmpegRunner(settings.media.ffmpeg_bin)
            pc: PcCoordinator | None = None
            if settings.media.helper_token:
                if not settings.telegram.owner_id or not settings.telegram.bot_token:
                    raise ValueError("PC helper requires a configured Telegram owner and bot")
                if settings.media.helper_token == settings.telegram.bot_token:
                    raise ValueError("PC helper requires a dedicated token")
                if settings.media.preferred_video_backend == "cpu":
                    raise ValueError("Use MEDIA_PREFERRED_VIDEO_BACKEND=auto with the PC helper")
                pc = PcCoordinator(settings.media.helper_token, settings.media.ffprobe_bin)
                listener = await pc.start()
                stack.push_async_callback(listener.cleanup)
            video = await VideoEngine.create(settings.media, settings.jobs.gpu_concurrency, pc)
            fetch_backend_registry = FetchBackendRegistry()
            fetch_backend_registry.register(
                OpenAudioBackend(
                    safe_http_client,
                    storage_service,
                    MediaProbe(settings.media.ffprobe_bin),
                    oauth_token=settings.yandex_music.oauth_token.get_secret_value(),
                    quality=settings.yandex_music.quality,
                    cookies_file=settings.yandex_music.cookies_file,
                    yt_dlp_runner=yt_dlp_runner,
                    ffmpeg=ffmpeg,
                    source_access=source_access_service,
                )
            )
            fetch_backend_registry.register(PublicVideoFetchBackend(public_resolver, ffmpeg))
            fetch_backend_registry.register(SafeHttpFetchBackend(safe_http_client))
            fetch_backend_registry.register(
                InstagramFetchBackend(instagram, safe_http_client, ffmpeg)
            )
            fetch_backend_registry.register(
                YtDlpFetchBackend(
                    yt_dlp_runner,
                    cookie_registry=cookie_profile_registry,
                    source_access=source_access_service,
                    failure_classifier=lambda exc, authenticated: classify_youtube_error(
                        exc, authenticated=authenticated
                    ),
                )
            )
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
            delivery_service = DeliveryService(
                delivery_repo,
                video_resource=JobResourceClass.GPU if video.nvenc else JobResourceClass.CPU,
            )
            terminal_reconciler = JobTerminalReconciler(
                download_service, delivery_repo, job_service
            )

            job_handler_registry = JobHandlerRegistry()
            download_handler = DownloadJobHandler(
                session_factory,
                download_service,
                source_registry,
                source_repo,
                media_service,
                storage_service,
                fetch_backend_registry,
                MediaProbe(settings.media.ffprobe_bin),
                max_total_bytes_per_item=settings.downloads.generic_web_max_total_bytes_per_item,
                job_service=job_service,
                allowed_users_by_source={
                    "instagram": settings.source_auth.instagram_allowed_user_ids,
                    "youtube": settings.source_auth.youtube_allowed_user_ids,
                },
                ffmpeg=ffmpeg,
                video=video,
            )
            job_handler_registry.register(download_handler)
            job_handler_registry.register(AssetAcquisitionJobHandler(download_handler))
            delivery_reconciler = None
            telegram_gateway: TelegramGateway | None = None
            workspace: Workspace | None = None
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
                async with session_factory() as db:
                    set_event_level((await read_policy(db)).log_level)
                workspace = Workspace(
                    Operations(
                        settings, download_service, job_service, delivery_service, UserRepository()
                    ),
                    session_factory,
                    telegram_gateway,
                    safe_http_client,
                    storage_service,
                    cookie_profile_registry,
                    video=video,
                    pc=pc,
                )
                if not telegram_only:
                    job_handler_registry.register(MediaWorker(workspace, "media_edit"))
                    job_handler_registry.register(MediaWorker(workspace, "telegram_import"))
                job_handler_registry.register(
                    TelegramUpdateJobHandler(
                        TelegramUpdateRouter(
                            workspace=workspace,
                            session_factory=session_factory,
                            gateway=telegram_gateway,
                            download_service=download_service,
                            job_service=job_service,
                            delivery_service=delivery_service,
                        )
                    )
                )
                job_handler_registry.register(TelegramCleanupJobHandler(telegram_gateway))
                job_handler_registry.register(
                    ButtonUpdateHandler(session_factory, telegram_gateway)
                )
                job_handler_registry.register(
                    AudioDeliveryJobHandler(
                        session_factory,
                        telegram_gateway,
                        storage_service,
                        settings.media.ffmpeg_bin,
                        downloads=download_handler,
                    )
                )
                job_handler_registry.register(
                    DeliveryJobHandler(
                        session_factory,
                        delivery_repo,
                        telegram_gateway,
                        storage_service,
                        TelegramDeliveryPlanner(
                            max_upload_bytes=settings.telegram.max_upload_bytes
                        ),
                        job_service,
                        catalog=SongCatalog(safe_http_client),
                        downloads=download_handler,
                        encoder=VideoNoteEncoder(
                            settings.media.ffmpeg_bin, settings.media.ffprobe_bin, video=video
                        ),
                    )
                )
                delivery_reconciler = DeliveryReconciler(
                    delivery_repo,
                    job_service,
                    telegram_only=telegram_only,
                    deliveries=delivery_service,
                )
                download_service.set_delivery_reconciler(delivery_reconciler)
            if not telegram_only:
                job_handler_registry.register(
                    AudioDerivationJobHandler(
                        session_factory=session_factory,
                        storage=storage_service,
                        media=media_service,
                        ffmpeg_bin=settings.media.ffmpeg_bin,
                        media_probe=MediaProbe(settings.media.ffprobe_bin),
                    )
                )
            job_handler_registry.freeze()

            # Background worker and scheduler
            job_scheduler = JobScheduler(
                session_factory=session_factory,
                job_service=job_service,
                delivery_reconciler=delivery_reconciler,
                terminal_reconciler=terminal_reconciler,
                storage=storage_service,
            )
            await job_scheduler.start()
            stack.push_async_callback(job_scheduler.stop)

            cfg = settings.jobs
            load_limits = LoadLimits() if cfg.adaptive_concurrency else None

            def pool(
                name: str,
                maximum: int,
                resource: JobResourceClass,
                *,
                types: frozenset[str] | None = None,
                adaptive: bool = False,
                queue: str = "default",
            ) -> JobWorker:
                return JobWorker(
                    session_factory=session_factory,
                    repository=job_repo,
                    handler_registry=job_handler_registry,
                    worker_id=f"{cfg.worker_id}-{name}",
                    max_concurrency=maximum,
                    lease_seconds=cfg.lease_seconds,
                    heartbeat_seconds=cfg.heartbeat_seconds,
                    poll_interval_seconds=min(cfg.poll_interval_seconds, 0.2)
                    if queue == "commands"
                    else cfg.poll_interval_seconds,
                    per_user_concurrency=cfg.per_user_concurrency,
                    resource_classes=[resource],
                    terminal_observer=terminal_reconciler,
                    queue_name=queue,
                    job_types=types,
                    load_limits=load_limits if adaptive else None,
                    record_job=record_job,
                )

            # Existing pending jobs keep their queue. Only the claim filters change.
            resolution = frozenset({"download"})
            network_worker = pool(
                "network",
                cfg.network_concurrency,
                JobResourceClass.NETWORK,
                types=job_handler_registry.registered_types - resolution,
                adaptive=True,
            )
            job_workers = [
                pool("telegram", cfg.telegram_concurrency, JobResourceClass.TELEGRAM),
                network_worker,
                pool(
                    "resolve",
                    cfg.resolve_concurrency,
                    JobResourceClass.NETWORK,
                    types=resolution,
                    adaptive=True,
                ),
                pool("io", cfg.io_concurrency, JobResourceClass.IO, adaptive=True),
                pool("cpu", cfg.cpu_concurrency, JobResourceClass.CPU, adaptive=True),
                pool("gpu", cfg.gpu_concurrency, JobResourceClass.GPU, adaptive=True),
            ]
            if workspace:
                job_workers.extend(
                    [
                        pool("songs", 1, JobResourceClass.TELEGRAM, queue="songs"),
                        pool(
                            "commands",
                            cfg.command_concurrency,
                            JobResourceClass.IO,
                            queue="commands",
                        ),
                        pool(
                            "replies",
                            cfg.command_concurrency,
                            JobResourceClass.TELEGRAM,
                            queue="commands",
                        ),
                    ]
                )
            for worker in job_workers:
                await worker.start()
                stack.push_async_callback(worker.stop)

            log.info(
                "runtime_ready",
                telegram_only=telegram_only,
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
                workspace=workspace,
            )
        except Exception:
            await stack.aclose()
            raise

    async def close(self) -> None:
        await self._exit_stack.aclose()
        log.info("runtime_closed")


async def run() -> None:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            pass

    runtime = await Runtime.create()
    if not runtime.settings.runtime.run_forever:
        await runtime.close()
        return

    try:
        await stop.wait()
    finally:
        await runtime.close()
