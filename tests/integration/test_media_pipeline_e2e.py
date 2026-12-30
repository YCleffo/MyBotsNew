"""PostgreSQL and local HTTP fixtures for the durable media pipeline."""

from __future__ import annotations

import asyncio
import base64
import os
import shutil
import uuid
from collections.abc import AsyncGenerator, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from mybots.core.errors import RetryableJobError
from mybots.db.models.delivery import DeliveryItemRow
from mybots.db.models.downloads import DownloadRequestItemRow, DownloadRequestRow
from mybots.db.models.jobs import JobRow
from mybots.db.models.media import (
    MediaAssetRow,
    MediaCollectionItemRow,
    MediaCollectionRow,
    MediaItemRow,
    MediaOriginRow,
)
from mybots.db.models.telegram import TelegramActionTokenRow
from mybots.db.repositories.delivery import DeliveryRepositoryImpl
from mybots.db.repositories.downloads import DownloadRepositoryImpl
from mybots.db.repositories.jobs import JobRepositoryImpl
from mybots.db.repositories.sources import SourceRepositoryImpl
from mybots.db.repositories.users import UserRepositoryImpl
from mybots.delivery.reconciler import DeliveryReconciler
from mybots.downloads.handler import AssetAcquisitionJobHandler, DownloadJobHandler
from mybots.downloads.models import DownloadItemStatus, DownloadRequestCreateInput
from mybots.downloads.service import DownloadRequestService
from mybots.jobs.handlers import JobHandlerRegistry
from mybots.jobs.models import JobResourceClass
from mybots.jobs.service import JobService
from mybots.jobs.terminal import JobTerminalReconciler
from mybots.jobs.worker import JobWorker
from mybots.media.ffmpeg import FfmpegRunner
from mybots.media.probe import MediaProbe
from mybots.media.repository import MediaRepository
from mybots.media.service import MediaService
from mybots.sources.backends.yt_dlp import YtDlpRunner
from mybots.sources.fetch import FetchBackendRegistry, SafeHttpFetchBackend
from mybots.sources.generic_web.adapter import GenericWebAdapter
from mybots.sources.instagram.adapter import InstagramAdapter
from mybots.sources.instagram.extractor import InstagramExtractor
from mybots.sources.instagram.fetch import InstagramFetchBackend
from mybots.sources.registry import SourceRegistry
from mybots.storage.http import SafeHttpClient
from mybots.storage.service import StorageService
from tests.test_instagram_unit import FixtureRunner, photo, video

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/lXcAAAAASUVORK5CYII="
)


async def create_mp4_fixture(path: Path, color: str) -> None:
    process = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-v",
        "error",
        "-f",
        "lavfi",
        "-i",
        f"color=c={color}:s=16x16:r=1",
        "-t",
        "1",
        "-c:v",
        "mpeg4",
        "-y",
        str(path),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _stdout, stderr = await process.communicate()
    assert process.returncode == 0, stderr.decode(errors="replace")


class PublicResolver:
    def resolve(self, hostname: str, port: int) -> list[str]:
        return ["8.8.8.8"]


class PipelineSourceRepository(SourceRepositoryImpl):
    def __init__(self, source_key: str) -> None:
        self.source_key = source_key

    async def list_all(self, session: Any) -> Any:
        return [
            source for source in await super().list_all(session) if source.key == self.source_key
        ]


class Pipeline:
    def __init__(
        self,
        sessions: Any,
        temp: Path,
        responder: Any,
        total_limit: int = 4096,
        durable_fanout: bool = False,
        instagram_runner: YtDlpRunner | None = None,
        telegram_only: bool = False,
    ) -> None:
        self.sessions = sessions
        self.calls: list[str] = []

        def respond(request: httpx.Request) -> httpx.Response:
            self.calls.append(str(request.url))
            return responder(request)

        self.http = SafeHttpClient(
            max_bytes=4096, resolver=PublicResolver(), transport=httpx.MockTransport(respond)
        )
        self.sources = SourceRegistry()
        self.fetch = FetchBackendRegistry()
        self.adapter = GenericWebAdapter(http_client=self.http, max_asset_bytes=4096)
        if instagram_runner is None:
            self.sources.register(self.adapter)
            self.fetch.register(SafeHttpFetchBackend(self.http))
            source_key = "generic_web"
        else:
            instagram = InstagramExtractor(instagram_runner)
            self.sources.register(InstagramAdapter(instagram, self.http))
            self.fetch.register(InstagramFetchBackend(instagram, self.http, FfmpegRunner()))
            source_key = "instagram"
        self.sources.freeze()
        self.fetch.freeze()
        self.jobs = JobRepositoryImpl()
        self.job_service = JobService(self.jobs)
        self.source_repository = PipelineSourceRepository(source_key)
        self.downloads = DownloadRequestService(
            DownloadRepositoryImpl(), self.sources, self.source_repository, self.job_service
        )
        self.media = MediaService(MediaRepository())
        self.storage = StorageService(temp / "media", temp / "tmp", telegram_only=telegram_only)
        self.handler = DownloadJobHandler(
            sessions,
            self.downloads,
            self.sources,
            self.source_repository,
            self.media,
            self.storage,
            self.fetch,
            MediaProbe("ffprobe"),
            max_total_bytes_per_item=total_limit,
            job_service=self.job_service if durable_fanout else None,
        )
        registry = JobHandlerRegistry()
        registry.register(self.handler)
        if durable_fanout:
            registry.register(AssetAcquisitionJobHandler(self.handler))
        registry.freeze()
        self.terminal = JobTerminalReconciler(self.downloads, DeliveryRepositoryImpl())
        self.worker = JobWorker(
            sessions,
            self.jobs,
            registry,
            terminal_observer=self.terminal,
        )
        self.queue = uuid.uuid4().hex

    async def create(self, url: str, *, max_attempts: int = 5) -> tuple[uuid.UUID, uuid.UUID]:
        async with self.sessions() as session:
            async with session.begin():
                user = await UserRepositoryImpl().create_user(session)
                aggregate = await self.downloads.create_request(
                    session, DownloadRequestCreateInput(user_id=user.id, raw_input=url)
                )
                job = (
                    await session.execute(
                        select(JobRow).where(JobRow.request_id == aggregate.request.id)
                    )
                ).scalar_one()
                job.queue_name = self.queue
                job.max_attempts = max_attempts
                await session.flush()
                return aggregate.request.id, job.id

    async def run_one(self) -> None:
        async with self.sessions() as session:
            async with session.begin():
                claimed = await self.jobs.claim_next_job(
                    session,
                    "phase6-e2e",
                    90,
                    allowed_job_types=["download"],
                    queue_name=self.queue,
                )
        assert claimed is not None
        await self.worker.run_job(*claimed)

    async def run_one_asset(self) -> None:
        async with self.sessions() as session:
            async with session.begin():
                claimed = await self.jobs.claim_next_job(
                    session,
                    "phase6-asset",
                    90,
                    allowed_job_types=["asset_acquisition"],
                    queue_name=self.queue,
                )
        assert claimed is not None
        await self.worker.run_job(*claimed)

    async def retry_now(self, job_id: uuid.UUID) -> None:
        async with self.sessions() as session:
            async with session.begin():
                row = await session.get(JobRow, job_id)
                assert row is not None and row.status == "retry_wait"
                row.available_at = datetime.now(UTC)

    async def rows(self, request_id: uuid.UUID) -> dict[str, Any]:
        async with self.sessions() as session:
            request = await session.get(DownloadRequestRow, request_id)
            assert request is not None
            items = (
                (
                    await session.execute(
                        select(DownloadRequestItemRow).where(
                            DownloadRequestItemRow.request_id == request_id
                        )
                    )
                )
                .scalars()
                .all()
            )
            origins = (
                (
                    await session.execute(
                        select(MediaOriginRow).where(
                            MediaOriginRow.request_item_id.in_([item.id for item in items])
                        )
                    )
                )
                .scalars()
                .all()
            )
            media = (
                (
                    await session.execute(
                        select(MediaItemRow).where(
                            MediaItemRow.id.in_([origin.media_item_id for origin in origins])
                        )
                    )
                )
                .scalars()
                .all()
            )
            assets = (
                (
                    await session.execute(
                        select(MediaAssetRow).where(
                            MediaAssetRow.media_item_id.in_([item.id for item in media])
                        )
                    )
                )
                .scalars()
                .all()
            )
            collections = (
                (
                    await session.execute(
                        select(MediaCollectionRow).where(
                            MediaCollectionRow.request_item_id.in_([item.id for item in items])
                        )
                    )
                )
                .scalars()
                .all()
            )
            links = (
                (
                    await session.execute(
                        select(MediaCollectionItemRow).where(
                            MediaCollectionItemRow.collection_id.in_(
                                [collection.id for collection in collections]
                            )
                        )
                    )
                )
                .scalars()
                .all()
            )
            return dict(
                request=request,
                items=items,
                origins=origins,
                media=media,
                assets=assets,
                collections=collections,
                links=links,
            )


class PipelineFactory(Protocol):
    def __call__(
        self,
        responder: Callable[[httpx.Request], Any],
        total_limit: int = 4096,
        durable_fanout: bool = False,
        instagram_runner: YtDlpRunner | None = None,
    ) -> Pipeline: ...


@pytest.fixture
async def pipeline(tmp_path: Path) -> AsyncGenerator[PipelineFactory, None]:
    url = os.getenv("MYBOTS_TEST_DATABASE_URL")
    if not url:
        pytest.skip("MYBOTS_TEST_DATABASE_URL is not set; skipping integration E2E")
    engine = create_async_engine(url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:

        def factory(
            responder: Callable[[httpx.Request], Any],
            total_limit: int = 4096,
            durable_fanout: bool = False,
            instagram_runner: YtDlpRunner | None = None,
        ) -> Pipeline:
            return Pipeline(
                sessions, tmp_path, responder, total_limit, durable_fanout, instagram_runner
            )

        yield factory
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.parametrize("missing_photo", [False, True])
async def test_instagram_carousel_durable_pipeline(
    pipeline: PipelineFactory, tmp_path: Path, missing_photo: bool
) -> None:
    movie = tmp_path / "clip.mp4"
    await create_mp4_fixture(movie, "blue")
    shortcode = uuid.uuid4().hex[:12]
    info = {
        "id": shortcode,
        "_type": "playlist",
        "description": "Carousel caption",
        "entries": [
            photo(f"{shortcode}-a", "first"),
            video(f"{shortcode}-b", acodec="none"),
            photo(f"{shortcode}-c", "last"),
        ],
    }

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/clip.mp4":
            return httpx.Response(
                200, headers={"content-type": "video/mp4"}, content=movie.read_bytes()
            )
        if missing_photo and request.url.path == "/last.jpg":
            return httpx.Response(404)
        return httpx.Response(200, headers={"content-type": "image/png"}, content=PNG)

    app = pipeline(
        respond, durable_fanout=True, instagram_runner=FixtureRunner(info, info, info, info)
    )
    url = f"https://www.instagram.com/p/{shortcode}/"
    request_id, _job_id = await app.create(url)
    await app.run_one()
    rows = await app.rows(request_id)
    assert rows["request"].status == "running"
    async with app.sessions() as session:
        scheduled = (
            await session.scalars(select(JobRow).where(JobRow.request_id == request_id))
        ).all()
        assert len(scheduled) == 4
        assert {job.concurrency_key for job in scheduled} == {"source:instagram"}
    for _ in range(3):
        await app.run_one_asset()
    rows = await app.rows(request_id)
    assert rows["request"].status == ("failed" if missing_photo else "completed")
    assert rows["collections"][0].kind == "carousel"
    ordered_links = sorted(rows["links"], key=lambda link: link.position)
    assets_by_item = {asset.media_item_id: asset for asset in rows["assets"]}
    assert [assets_by_item[link.media_item_id].media_kind for link in ordered_links] == [
        "image",
        "video",
        "image",
    ]
    assert [assets_by_item[link.media_item_id].state for link in ordered_links] == [
        "available",
        "available",
        "failed" if missing_photo else "available",
    ]
    repository = DeliveryRepositoryImpl()
    async with app.sessions() as session:
        async with session.begin():
            delivery = await repository.create_intent(
                session,
                user_id=rows["request"].user_id,
                chat_id=None,
                telegram_chat_id=123,
                reply_to_message_id=None,
                message_thread_id=None,
                download_request_id=request_id,
            )
            assert (
                await DeliveryReconciler(repository, app.job_service).reconcile(session, request_id)
                == 1
            )
            delivered = (
                (
                    await session.execute(
                        select(DeliveryItemRow)
                        .where(DeliveryItemRow.delivery_id == delivery.id)
                        .order_by(DeliveryItemRow.position)
                    )
                )
                .scalars()
                .all()
            )
            assert len(delivered) == (2 if missing_photo else 3)
            assert "Carousel caption" in (delivered[0].caption or "")
            assert all(item.caption == delivered[0].caption for item in delivered)
            delivery_job = await session.scalar(
                select(JobRow).where(JobRow.request_id == request_id, JobRow.type == "delivery")
            )
            assert delivery_job is not None
            tokens = (
                await session.scalars(
                    select(TelegramActionTokenRow).where(
                        TelegramActionTokenRow.delivery_id == delivery.id
                    )
                )
            ).all()
            assert len(tokens) == 1 and tokens[0].asset_id == delivered[1].asset_id
            assert tokens[0].action_kind == "video_note"
            assert delivery_job.payload["actions"] == [
                {"kind": "video_note", "text": "Кружочек", "token": tokens[0].token}
            ]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_image_pipeline(pipeline: PipelineFactory) -> None:
    app = pipeline(
        lambda _req: httpx.Response(200, headers={"content-type": "image/png"}, content=PNG)
    )
    request_id, job_id = await app.create("https://media.example/a.png")
    await app.run_one()
    rows = await app.rows(request_id)
    assert rows["request"].status == "completed"
    assert rows["items"][0].status == "completed"
    assert (len(rows["media"]), len(rows["origins"]), len(rows["assets"])) == (1, 1, 1)
    asset = rows["assets"][0]
    assert asset.state == "available" and asset.size_bytes > 0 and asset.sha256
    assert asset.width > 0 and asset.height > 0
    assert app.storage.resolve_path(asset.storage_key).is_file()
    async with app.sessions() as session:
        assert (await session.get(JobRow, job_id)).status == "succeeded"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_404_terminal_failure(pipeline: PipelineFactory) -> None:
    app = pipeline(lambda _req: httpx.Response(404))
    request_id, job_id = await app.create("https://media.example/missing.png")
    await app.run_one()
    rows = await app.rows(request_id)
    assert rows["request"].status == rows["items"][0].status == "failed"
    assert rows["items"][0].error_code == "remote_rejected"
    async with app.sessions() as session:
        assert (await session.get(JobRow, job_id)).status == "failed"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_retry_then_success_and_exhaustion(pipeline: PipelineFactory) -> None:
    count = 0

    def respond(_req: httpx.Request) -> httpx.Response:
        nonlocal count
        count += 1
        return (
            httpx.Response(503)
            if count == 1
            else httpx.Response(200, headers={"content-type": "image/png"}, content=PNG)
        )

    app = pipeline(respond)
    request_id, job_id = await app.create("https://media.example/retry.png")
    await app.run_one()
    assert (await app.rows(request_id))["items"][0].status == "running"
    await app.retry_now(job_id)
    await app.run_one()
    rows = await app.rows(request_id)
    assert rows["request"].status == "completed"
    assert (len(rows["media"]), len(rows["origins"]), len(rows["assets"])) == (1, 1, 1)
    assert len(list(app.storage.root.rglob("source-image"))) == 1

    failed = pipeline(lambda _req: httpx.Response(503))
    failed_id, failed_job = await failed.create("https://media.example/exhaust.png", max_attempts=2)
    await failed.run_one()
    assert (await failed.rows(failed_id))["items"][0].status == "running"
    await failed.retry_now(failed_job)
    await failed.run_one()
    assert (await failed.rows(failed_id))["request"].status == "failed"
    assert (await failed.rows(failed_id))["items"][0].status == "failed"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_collection_order_and_total_budget(pipeline: PipelineFactory) -> None:
    def respond(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/article":
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                text='<img src="/1.png"><img src="/2.png"><img src="/3.png">',
            )
        return httpx.Response(200, headers={"content-type": "image/png"}, content=PNG)

    app = pipeline(respond, total_limit=len(PNG) * 2)
    request_id, _job_id = await app.create("https://media.example/article")
    await app.run_one()
    rows = await app.rows(request_id)
    assert rows["request"].status == "failed"
    assert rows["items"][0].error_code == "collection_size_limit_exceeded"
    assert (
        len(rows["collections"]),
        len(rows["media"]),
        len(rows["origins"]),
        len(rows["links"]),
    ) == (1, 3, 3, 3)
    assert [link.position for link in rows["links"]] == [1, 2, 3]
    assert len([asset for asset in rows["assets"] if asset.state == "available"]) == 2
    assert "https://media.example/3.png" not in app.calls
    assert not list(app.storage.temp_root.glob("mybots-*"))


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        ("source_access_challenge_required", "source_access_challenge_required"),
        ("unexpected_internal_failure", "asset_acquisition_failed"),
    ],
)
async def test_failed_asset_keeps_safe_reason_when_last_sibling_succeeds(
    pipeline: PipelineFactory, reason: str, expected: str
) -> None:
    def respond(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/html"},
            text='<img src="/one.png"><img src="/two.png">',
        )

    app = pipeline(respond, durable_fanout=True)
    request_id, parent = await app.create("https://media.example/article")
    await app.run_one()
    async with app.sessions() as db, db.begin():
        failed, success = (
            await db.scalars(select(JobRow).where(JobRow.parent_job_id == parent))
        ).all()
        failed.status = "failed"
        failed.last_error_code = reason
        failed.last_error_message = "private extractor details"
        success.status = "succeeded"
        await db.flush()
        await app.terminal.reconcile_job(db, success.id)
    item = (await app.rows(request_id))["items"][0]
    assert item.status == "failed" and item.error_code == expected
    assert "private extractor details" not in item.error_message


@pytest.mark.integration
@pytest.mark.asyncio
async def test_durable_collection_children_complete_independently(
    pipeline: PipelineFactory,
) -> None:
    def respond(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/article":
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                text='<img src="/one.png"><img src="/two.png">',
            )
        return httpx.Response(200, headers={"content-type": "image/png"}, content=PNG)

    app = pipeline(respond, durable_fanout=True)
    request_id, parent_job_id = await app.create("https://media.example/article")
    await app.run_one()
    async with app.sessions() as session:
        parent = await session.get(JobRow, parent_job_id)
        children = (
            (
                await session.execute(
                    select(JobRow)
                    .where(JobRow.parent_job_id == parent_job_id)
                    .order_by(JobRow.created_at, JobRow.id)
                )
            )
            .scalars()
            .all()
        )
    assert parent is not None and parent.status == "succeeded"
    assert len(children) == 2
    assert all(
        child.type == "asset_acquisition" and child.status == "pending" for child in children
    )
    assert (await app.rows(request_id))["items"][0].status == "running"

    await app.run_one_asset()
    assert (await app.rows(request_id))["items"][0].status == "running"
    await app.run_one_asset()
    rows = await app.rows(request_id)
    assert rows["items"][0].status == "completed"
    assert rows["request"].status == "completed"
    assert len([asset for asset in rows["assets"] if asset.state == "available"]) == 2
    assert [link.position for link in rows["links"]] == [1, 2]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_mp4_pipeline(pipeline: PipelineFactory, tmp_path: Path) -> None:
    assert shutil.which("ffmpeg") and shutil.which("ffprobe")
    path = tmp_path / "fixture.mp4"
    await create_mp4_fixture(path, "red")
    payload = path.read_bytes()
    app = pipeline(
        lambda _req: httpx.Response(200, headers={"content-type": "video/mp4"}, content=payload),
        total_limit=4096,
    )
    request_id, _job_id = await app.create("https://media.example/fixture.mp4")
    await app.run_one()
    rows = await app.rows(request_id)
    assert rows["request"].status == "completed"
    asset = rows["assets"][0]
    assert asset.state == "available" and asset.container and asset.video_codec
    assert asset.duration_ms > 0 and asset.width > 0 and asset.height > 0
    assert asset.size_bytes > 0 and asset.sha256 and asset.ffprobe


@pytest.mark.integration
@pytest.mark.asyncio
async def test_collection_image_image_video(pipeline: PipelineFactory, tmp_path: Path) -> None:
    assert shutil.which("ffmpeg") and shutil.which("ffprobe")
    video = tmp_path / "collection.mp4"
    await create_mp4_fixture(video, "blue")

    def respond(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/article":
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                text='<img src="/1.png"><img src="/2.png"><video src="/3.mp4"></video>',
            )
        return httpx.Response(
            200,
            headers={"content-type": "video/mp4" if req.url.path.endswith("mp4") else "image/png"},
            content=video.read_bytes() if req.url.path.endswith("mp4") else PNG,
        )

    app = pipeline(respond, total_limit=4096)
    request_id, _job_id = await app.create("https://media.example/article")
    await app.run_one()
    rows = await app.rows(request_id)
    assert rows["request"].status == "completed"
    assert (
        len(rows["items"]),
        len(rows["collections"]),
        len(rows["media"]),
        len(rows["origins"]),
        len(rows["links"]),
        len(rows["assets"]),
    ) == (1, 1, 3, 3, 3, 3)
    assert [link.position for link in rows["links"]] == [1, 2, 3]
    assert all(asset.state == "available" for asset in rows["assets"])


@pytest.mark.integration
@pytest.mark.asyncio
async def test_fanout_rolls_back_graph_with_first_child_on_failure(
    pipeline: PipelineFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    def respond(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/fanout":
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                text='<img src="/first.png"><img src="/second.png">',
            )
        return httpx.Response(200, headers={"content-type": "image/png"}, content=PNG)

    app = pipeline(respond, durable_fanout=True)
    request_id, parent = await app.create("https://media.example/fanout")
    original_enqueue = app.job_service.enqueue

    async def fail_first_child(*args: Any, **kwargs: Any) -> Any:
        result = await original_enqueue(*args, **kwargs)
        if args[1] == "asset_acquisition":
            raise RetryableJobError("Fault after child enqueue", "fixture_crash")
        return result

    with monkeypatch.context() as injected:
        injected.setattr(app.job_service, "enqueue", fail_first_child)
        await app.run_one()
    rows = await app.rows(request_id)
    assert not (rows["media"] or rows["origins"] or rows["assets"] or rows["collections"])
    async with app.sessions() as session:
        assert not (
            await session.scalars(
                select(JobRow).where(
                    JobRow.request_id == request_id, JobRow.type == "asset_acquisition"
                )
            )
        ).all()

    await app.retry_now(parent)
    await app.run_one()
    await app.run_one_asset()
    await app.run_one_asset()
    completed = await app.rows(request_id)
    assert completed["request"].status == "completed"
    assert len(completed["assets"]) == 2 and all(
        asset.state == "available" for asset in completed["assets"]
    )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_reentry_after_reservation_and_final_file(pipeline: PipelineFactory) -> None:
    calls = 0

    def respond(_req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 2:
            return httpx.Response(503)
        return httpx.Response(200, headers={"content-type": "image/png"}, content=PNG)

    app = pipeline(respond)
    request_id, job_id = await app.create("https://media.example/reservation.png")
    await app.run_one()  # graph and asset reservation committed before fetch 503
    rows = await app.rows(request_id)
    assert (len(rows["media"]), len(rows["origins"]), len(rows["assets"])) == (1, 1, 1)
    assert rows["assets"][0].state == "creating"
    await app.retry_now(job_id)
    original = app.media.repository.mark_asset_available
    failed_once = False

    async def crash_after_file(*args: Any, **kwargs: Any) -> None:
        nonlocal failed_once
        if not failed_once:
            failed_once = True
            raise RetryableJobError("fixture crash", "fixture_crash")
        await original(*args, **kwargs)

    app.media.repository.mark_asset_available = crash_after_file
    await app.run_one()  # final file exists, DB mark did not commit
    rows = await app.rows(request_id)
    assert app.storage.resolve_path(rows["assets"][0].storage_key).is_file()
    await app.retry_now(job_id)
    await app.run_one()
    rows = await app.rows(request_id)
    assert rows["request"].status == "completed"
    assert (len(rows["media"]), len(rows["origins"]), len(rows["assets"])) == (1, 1, 1)
    assert len(list(app.storage.root.rglob("source-image"))) == 1


class ChunkedStream(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield PNG
        yield b"x" * 4096


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("chunked", [False, True])
async def test_asset_oversize_cleans_temporary_file(
    pipeline: PipelineFactory, chunked: bool
) -> None:
    def respond(_req: httpx.Request) -> httpx.Response:
        if chunked:
            return httpx.Response(
                200, headers={"content-type": "image/png"}, stream=ChunkedStream()
            )
        return httpx.Response(200, headers={"content-type": "image/png"}, content=b"x" * 5000)

    app = pipeline(respond)
    request_id, _job_id = await app.create("https://media.example/oversize.png")
    await app.run_one()
    rows = await app.rows(request_id)
    assert rows["request"].status == "failed"
    assert not any(asset.state == "available" for asset in rows["assets"])
    assert not list(app.storage.temp_root.glob("mybots-*"))


@pytest.mark.integration
@pytest.mark.asyncio
async def test_retry_reuses_available_collection_asset_within_budget(
    pipeline: PipelineFactory,
) -> None:
    second_attempts = 0

    def respond(req: httpx.Request) -> httpx.Response:
        nonlocal second_attempts
        if req.url.path == "/gallery":
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                text='<img src="/1.png"><img src="/2.png">',
            )
        if req.url.path == "/2.png":
            second_attempts += 1
            if second_attempts == 1:
                return httpx.Response(503)
        return httpx.Response(200, headers={"content-type": "image/png"}, content=PNG)

    app = pipeline(respond, total_limit=len(PNG) * 2)
    request_id, job_id = await app.create("https://media.example/gallery")
    await app.run_one()
    rows = await app.rows(request_id)
    assert [asset.state for asset in rows["assets"]].count("available") == 1
    await app.retry_now(job_id)
    await app.run_one()
    rows = await app.rows(request_id)
    assert rows["request"].status == "completed"
    assert [asset.state for asset in rows["assets"]].count("available") == 2
    assert sum(asset.size_bytes for asset in rows["assets"]) == len(PNG) * 2


@pytest.mark.integration
@pytest.mark.asyncio
async def test_cancelled_job_reconciles_item_and_request(pipeline: PipelineFactory) -> None:
    app = pipeline(
        lambda _req: httpx.Response(200, headers={"content-type": "image/png"}, content=PNG)
    )
    request_id, job_id = await app.create("https://media.example/cancelled.png")
    async with app.sessions() as session:
        async with session.begin():
            assert await app.jobs.request_cancel(session, job_id)
            assert await app.terminal.reconcile(session) >= 1
    rows = await app.rows(request_id)
    assert rows["request"].status == "cancelled"
    assert rows["items"][0].status == "cancelled"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_terminal_sweep_repairs_running_item_with_safe_error(
    pipeline: PipelineFactory,
) -> None:
    app = pipeline(lambda _req: httpx.Response(503))
    request_id, job_id = await app.create("https://media.example/lease-exhausted.png")
    rows = await app.rows(request_id)
    async with app.sessions() as session:
        async with session.begin():
            await app.downloads.transition_item_status(
                session, rows["items"][0].id, DownloadItemStatus.RUNNING
            )
            job = await session.get(JobRow, job_id)
            assert job is not None
            job.status = "failed"
            job.last_error_code = "unhandled_exception"
            job.last_error_message = "secret fixture value"
    async with app.sessions() as session:
        async with session.begin():
            assert await app.terminal.reconcile(session) >= 1
    rows = await app.rows(request_id)
    assert rows["request"].status == "failed"
    assert rows["items"][0].status == "failed"
    assert rows["items"][0].error_code == "unhandled_exception"
    assert rows["items"][0].error_message == "Download failed"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_reclaimed_duplicate_download_skips_completed_item(
    pipeline: PipelineFactory,
) -> None:
    app = pipeline(
        lambda _req: httpx.Response(200, headers={"content-type": "image/png"}, content=PNG)
    )
    request_id, _ = await app.create("https://media.example/already-complete.png")
    await app.run_one()
    rows = await app.rows(request_id)
    item_id = rows["items"][0].id
    assert rows["request"].status == "completed"
    initial_calls = len(app.calls)
    assert initial_calls > 0

    async with app.sessions() as session:
        async with session.begin():
            duplicate, created = await app.job_service.enqueue(
                session,
                "download",
                JobResourceClass.NETWORK,
                uuid.uuid4().hex,
                {"request_item_id": str(item_id)},
                request_id=request_id,
                request_item_id=item_id,
            )
            assert created
            duplicate_row = await session.get(JobRow, duplicate.id)
            assert duplicate_row is not None
            duplicate_row.queue_name = app.queue

    await app.run_one()
    rows = await app.rows(request_id)
    assert rows["request"].status == "completed"
    assert len(app.calls) == initial_calls
    async with app.sessions() as session:
        duplicate_row = await session.get(JobRow, duplicate.id)
        assert duplicate_row is not None and duplicate_row.status == "succeeded"
