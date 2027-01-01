"""Telegram update to durable download to fake Bot API delivery."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import uuid
from collections.abc import AsyncGenerator, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy import select, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from mybots.config import load_settings
from mybots.db.models.delivery import DeliveryItemRow, DeliveryRow
from mybots.db.models.downloads import DownloadRequestItemRow, DownloadRequestRow
from mybots.db.models.jobs import JobRow
from mybots.db.models.media import MediaAssetRow
from mybots.db.models.telegram import TelegramPollingStateRow, TelegramUpdateRow
from mybots.db.repositories.delivery import DeliveryRepositoryImpl
from mybots.delivery.handler import DeliveryJobHandler
from mybots.delivery.reconciler import DeliveryReconciler
from mybots.jobs.handlers import JobHandlerRegistry
from mybots.jobs.terminal import JobTerminalReconciler
from mybots.jobs.worker import JobWorker
from mybots.journal import record_job
from mybots.media.audio_delivery import AudioDeliveryJobHandler
from mybots.sources.backends.yt_dlp import YtDlpRunner
from mybots.telegram.buttons import ButtonUpdateHandler
from mybots.telegram.cleanup import TelegramCleanupJobHandler
from mybots.telegram.client import TelegramBotApiClient
from mybots.telegram.delivery import TelegramDeliveryPlanner
from mybots.telegram.gateway import TelegramGateway
from mybots.telegram.ingress import TelegramIngress
from mybots.telegram.models import TelegramUpdate, parse_update
from mybots.telegram.polling import TelegramPollingService
from mybots.telegram.processor import TelegramUpdateJobHandler
from mybots.telegram.router import TelegramUpdateRouter
from tests.integration.test_media_pipeline_e2e import PNG, Pipeline, create_mp4_fixture


class FakeTelegram:
    def __init__(self) -> None:
        self.updates: list[dict[str, Any]] = []
        self.calls: list[tuple[str, bytes]] = []
        self.failures: dict[str, list[int]] = {}
        self.lose_response: set[str] = set()
        self.next_message_id = 1000
        self.commands = [{"command": "extra", "description": "Custom command"}]

    def respond(self, request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        body = request.content
        self.calls.append((method, body))
        if method in self.lose_response:
            self.lose_response.remove(method)
            raise httpx.ReadTimeout("simulated lost response", request=request)
        if self.failures.get(method):
            status = self.failures[method].pop(0)
            if status != 200:
                parameters = {"retry_after": 7} if status == 429 else {}
                return httpx.Response(
                    status,
                    json={
                        "ok": False,
                        "description": "fixture error",
                        "parameters": parameters,
                    },
                )
        if method == "getMe":
            result: Any = {"id": 1, "is_bot": True, "first_name": "fixture"}
        elif method == "getUpdates":
            result = self.updates
        elif method in {"getMyCommands", "setMyCommands"}:
            payload = json.loads(body)
            assert payload["scope"] == {"type": "all_private_chats"}
            if method == "setMyCommands":
                self.commands = payload["commands"]
                result = True
            else:
                result = self.commands
        elif method == "sendMediaGroup":
            count = len(re.findall(rb"attach://file\d+", body))
            result = [self._message() for _ in range(count)]
        else:
            result = self._message()
        return httpx.Response(200, json={"ok": True, "result": result})

    def _message(self) -> dict[str, Any]:
        self.next_message_id += 1
        return {"message_id": self.next_message_id, "photo": [{"file_id": "fixture"}]}

    def count(self, method: str) -> int:
        return sum(name == method for name, _ in self.calls)


class BotPipeline(Pipeline):
    def __init__(
        self,
        sessions: Any,
        temp: Path,
        responder: Any,
        fake: FakeTelegram,
        max_upload_bytes: int = 4096,
        *,
        instagram_runner: YtDlpRunner | None = None,
    ) -> None:
        only = load_settings().runtime.telegram_only
        super().__init__(
            sessions,
            temp,
            responder,
            telegram_only=only,
            instagram_runner=instagram_runner,
            durable_fanout=instagram_runner is not None,
        )
        self.http.max_bytes = 100_000
        self.adapter.max_asset_bytes = 100_000
        self.handler.max_total_bytes_per_item = 100_000
        self.fake = fake
        self.client = TelegramBotApiClient(
            base_url="http://telegram.invalid",
            token=SecretStr("test-token"),
            client=httpx.AsyncClient(transport=httpx.MockTransport(fake.respond)),
        )
        self.gateway = TelegramGateway(self.client, telegram_only=only)
        self.delivery_repository = DeliveryRepositoryImpl()
        self.router = TelegramUpdateRouter(
            session_factory=sessions,
            gateway=self.gateway,
            download_service=self.downloads,
            job_service=self.job_service,
        )
        self.ingress = TelegramIngress(sessions, self.job_service)
        update_handlers = JobHandlerRegistry()
        update_handlers.register(TelegramUpdateJobHandler(self.router))
        update_handlers.freeze()
        self.update_worker = JobWorker(sessions, self.jobs, update_handlers)
        self.delivery_reconciler = DeliveryReconciler(
            self.delivery_repository, self.job_service, telegram_only=only
        )
        registry = JobHandlerRegistry()
        registry.register(
            AudioDeliveryJobHandler(sessions, self.gateway, self.storage, downloads=self.handler)
        )
        registry.register(TelegramCleanupJobHandler(self.gateway))
        registry.register(ButtonUpdateHandler(sessions, self.gateway))
        registry.register(
            DeliveryJobHandler(
                sessions,
                self.delivery_repository,
                self.gateway,
                self.storage,
                TelegramDeliveryPlanner(max_upload_bytes=max_upload_bytes),
                self.job_service,
                downloads=self.handler,
            )
        )
        registry.freeze()
        self.delivery_worker = JobWorker(
            sessions,
            self.jobs,
            registry,
            terminal_observer=JobTerminalReconciler(
                self.downloads, self.delivery_repository, self.job_service
            ),
            record_job=record_job,
        )

    async def accept(self, text: str) -> uuid.UUID:
        update_id = uuid.uuid4().int % 1_000_000_000_000
        self.fake.updates = [
            {
                "update_id": update_id,
                "message": {
                    "message_id": 42,
                    "chat": {"id": 777, "type": "private"},
                    "from": {"id": 888, "is_bot": False, "first_name": "Test"},
                    "text": text,
                },
            }
        ]
        await self.gateway.get_me()
        updates = await self.gateway.get_updates()
        await self.ingress.accept(updates[0])
        await self.ingress.accept(updates[0])
        async with self.sessions() as session:
            inbox = await session.get(TelegramUpdateRow, update_id)
            assert inbox is not None and inbox.status == "received"
            assert inbox.raw_payload == self.fake.updates[0]
            jobs = (
                (
                    await session.execute(
                        select(JobRow).where(
                            JobRow.type == "telegram_update",
                            JobRow.idempotency_key == f"telegram_update:default:{update_id}",
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert len(jobs) == 1
        async with self.sessions() as session:
            async with session.begin():
                await session.execute(
                    update(JobRow)
                    .where(JobRow.idempotency_key == f"telegram_update:default:{update_id}")
                    .values(queue_name=self.queue)
                )
                claimed = await self.jobs.claim_next_job(
                    session,
                    "telegram-update-e2e",
                    90,
                    allowed_job_types=["telegram_update"],
                    queue_name=self.queue,
                )
        assert claimed is not None
        await self.update_worker.run_job(*claimed)
        async with self.sessions() as session:
            request = (
                await session.execute(
                    select(DownloadRequestRow).where(
                        DownloadRequestRow.telegram_update_id == update_id
                    )
                )
            ).scalar_one()
            inbox = await session.get(TelegramUpdateRow, update_id)
            assert inbox is not None and inbox.status == "processed"
            offset = await session.get(TelegramPollingStateRow, "default")
            assert offset is not None and offset.last_update_id >= update_id
            assert (
                len(
                    (
                        await session.execute(
                            select(DeliveryRow).where(DeliveryRow.download_request_id == request.id)
                        )
                    )
                    .scalars()
                    .all()
                )
                == 1
            )
            return request.id

    async def download_all(self, request_id: uuid.UUID) -> None:
        async with self.sessions() as session:
            async with session.begin():
                jobs = (
                    (
                        await session.execute(
                            select(JobRow).where(
                                JobRow.request_id == request_id, JobRow.type == "download"
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                for job in jobs:
                    job.queue_name = self.queue
        for _ in jobs:
            await self.run_one()

    async def queue_delivery(self, request_id: uuid.UUID, max_attempts: int = 5) -> uuid.UUID:
        async with self.sessions() as session:
            async with session.begin():
                assert await self.delivery_reconciler.reconcile(session) >= 1
                delivery = (
                    await session.execute(
                        select(DeliveryRow).where(DeliveryRow.download_request_id == request_id)
                    )
                ).scalar_one()
                assert delivery.job_id is not None
                job = await session.get(JobRow, delivery.job_id)
                assert job is not None
                job.queue_name = self.queue
                job.max_attempts = max_attempts
                return delivery.id

    async def send_one(self) -> None:
        await self.run_telegram_job("delivery")

    async def run_telegram_job(self, kind: str) -> None:
        async with self.sessions() as session:
            async with session.begin():
                claimed = await self.jobs.claim_next_job(
                    session,
                    "phase7-e2e",
                    90,
                    allowed_job_types=[kind],
                    queue_name=self.queue,
                )
        assert claimed is not None
        await self.delivery_worker.run_job(*claimed)

    async def delivery_rows(
        self, delivery_id: uuid.UUID
    ) -> tuple[DeliveryRow, list[DeliveryItemRow], JobRow]:
        async with self.sessions() as session:
            delivery = await session.get(DeliveryRow, delivery_id)
            assert delivery is not None and delivery.job_id is not None
            items = (
                (
                    await session.execute(
                        select(DeliveryItemRow)
                        .where(DeliveryItemRow.delivery_id == delivery_id)
                        .order_by(DeliveryItemRow.position)
                    )
                )
                .scalars()
                .all()
            )
            job = await session.get(JobRow, delivery.job_id)
            assert job is not None
            return delivery, list(items), job


class BotPipelineFactory(Protocol):
    def __call__(
        self,
        responder: Callable[[httpx.Request], Any],
        fake: FakeTelegram,
        max_upload_bytes: int = 4096,
        *,
        instagram_runner: YtDlpRunner | None = None,
    ) -> BotPipeline: ...


@pytest.fixture
async def bot_pipeline(tmp_path: Path) -> AsyncGenerator[BotPipelineFactory, None]:
    url = os.getenv("MYBOTS_TEST_DATABASE_URL")
    if not url:
        pytest.skip("MYBOTS_TEST_DATABASE_URL is not set; skipping Telegram E2E")
    engine = create_async_engine(url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:

        def factory(
            responder: Callable[[httpx.Request], Any],
            fake: FakeTelegram,
            max_upload_bytes: int = 4096,
            *,
            instagram_runner: YtDlpRunner | None = None,
        ) -> BotPipeline:
            return BotPipeline(
                sessions,
                tmp_path,
                responder,
                fake,
                max_upload_bytes,
                instagram_runner=instagram_runner,
            )

        yield factory
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "cleanup"),
    [
        ("/help", True),
        ("/heph@FixtureBot", True),
        ("/file__on", True),
        ("/queue", True),
        ("/cancel", True),
        ("/video https://media.example/a.mp4", True),
        ("Текст https://media.example/image.png @img", True),
        ("https://media.example/1.png,https://media.example/2.png", True),
        ("/unknown", False),
        ("без ссылки", False),
        ("/video bad-url", False),
    ],
)
async def test_private_input_cleanup_is_durable_and_does_not_quote_deleted_messages(
    bot_pipeline: BotPipelineFactory, body: str, cleanup: bool
) -> None:
    fake = FakeTelegram()
    app = bot_pipeline(lambda _: httpx.Response(404), fake)
    owner = uuid.uuid4().int % 10**12 + 1000
    uid = uuid.uuid4().int % 10**14
    update = parse_update(
        {
            "update_id": uid,
            "message": {
                "message_id": 89,
                "from": {"id": owner, "first_name": "Fixture"},
                "chat": {"id": owner, "type": "private"},
                "text": body,
            },
        }
    )
    await app.router.handle(update)
    await app.router.handle(update)
    assert fake.count("deleteMessage") == fake.count("sendMessage") == 0
    async with app.sessions.begin() as db:
        job = (
            await db.execute(
                select(JobRow).where(
                    JobRow.type == "telegram_cleanup",
                    JobRow.idempotency_key == f"telegram_cleanup:{owner}:89",
                )
            )
        ).scalar_one_or_none()
        result = (
            await db.execute(
                select(DeliveryRow).where(
                    DeliveryRow.telegram_chat_id == owner, DeliveryRow.target_kind == "telegram"
                )
            )
        ).scalar_one()
        assert result.reply_to_message_id == (None if cleanup else 89)
        if not cleanup:
            assert job is None
            return
        assert job is not None and job.payload == {"chat_id": owner, "message_id": 89}
        job.queue_name = app.queue
    fake.failures["deleteMessage"] = [429]
    await app.run_telegram_job("telegram_cleanup")
    await app.retry_now(job.id)
    await app.run_telegram_job("telegram_cleanup")
    assert fake.count("deleteMessage") == 2
    async with app.sessions() as db:
        assert (await db.get_one(JobRow, job.id)).status == "succeeded"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_full_image_update_download_delivery(bot_pipeline: BotPipelineFactory) -> None:
    fake = FakeTelegram()
    app = bot_pipeline(
        lambda _req: httpx.Response(200, headers={"content-type": "image/png"}, content=PNG), fake
    )
    request_id = await app.accept("https://media.example/image.png")
    await app.download_all(request_id)
    delivery_id = await app.queue_delivery(request_id)
    await app.send_one()
    delivery, items, job = await app.delivery_rows(delivery_id)
    assert delivery.status == "sent" and job.status == "succeeded"
    assert len(items) == 1 and items[0].status == "sent"
    assert fake.count("sendPhoto") == 1
    upload = next(body for method, body in fake.calls if method == "sendPhoto")
    assert b'name="caption"' in upload and b'name="text"' not in upload
    assert 'Источник: <a href="https://media.example/image.png">Generic Web</a>'.encode() in upload
    async with app.sessions() as session:
        assert (
            len(
                (
                    await session.execute(
                        select(MediaAssetRow).where(MediaAssetRow.id == items[0].asset_id)
                    )
                )
                .scalars()
                .all()
            )
            == 1
        )
        assert (
            len(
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
            == 1
        )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_telegram_retry_and_429(bot_pipeline: BotPipelineFactory) -> None:
    fake = FakeTelegram()
    fake.failures["sendPhoto"] = [503, 429]
    app = bot_pipeline(
        lambda _req: httpx.Response(200, headers={"content-type": "image/png"}, content=PNG), fake
    )
    request_id = await app.accept("https://media.example/retry.png")
    await app.download_all(request_id)
    delivery_id = await app.queue_delivery(request_id)
    await app.send_one()
    delivery, _items, job = await app.delivery_rows(delivery_id)
    assert delivery.status != "failed" and job.status == "retry_wait"
    await app.retry_now(job.id)
    await app.send_one()
    delivery, _items, job = await app.delivery_rows(delivery_id)
    assert delivery.status != "failed" and job.status == "retry_wait"
    assert (job.available_at - datetime.now(UTC)).total_seconds() >= 6
    await app.retry_now(job.id)
    await app.send_one()
    delivery, items, job = await app.delivery_rows(delivery_id)
    assert delivery.status == "sent" and job.status == "succeeded"
    assert items[0].status == "sent" and fake.count("sendPhoto") == 3
    assert len(app.calls) == 2  # no download on delivery retry


@pytest.mark.integration
@pytest.mark.asyncio
async def test_telegram_403_and_upload_limit(bot_pipeline: BotPipelineFactory) -> None:
    fake = FakeTelegram()
    fake.failures["sendPhoto"] = [403]
    app = bot_pipeline(
        lambda _req: httpx.Response(200, headers={"content-type": "image/png"}, content=PNG), fake
    )
    request_id = await app.accept("https://media.example/forbidden.png")
    await app.download_all(request_id)
    delivery_id = await app.queue_delivery(request_id)
    await app.send_one()
    delivery, items, job = await app.delivery_rows(delivery_id)
    assert delivery.status == "failed" and job.status == "failed"
    assert items[0].status == "failed" and fake.count("sendPhoto") == 1

    other = FakeTelegram()
    large = bot_pipeline(
        lambda _req: httpx.Response(200, headers={"content-type": "image/png"}, content=PNG),
        other,
        max_upload_bytes=1,
    )
    large_id = await large.accept("https://media.example/large.png")
    await large.download_all(large_id)
    large_delivery_id = await large.queue_delivery(large_id)
    await large.send_one()
    delivery, items, job = await large.delivery_rows(large_delivery_id)
    assert delivery.status == "failed" and job.status == "failed"
    assert job.last_error_code == "telegram_asset_too_large"
    assert items[0].status == "failed" and other.count("sendPhoto") == 0


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("kind,method", [("document", "sendDocument"), ("video", "sendVideo")])
async def test_full_video_and_document(
    bot_pipeline: BotPipelineFactory, tmp_path: Path, kind: str, method: str
) -> None:
    if kind == "video":
        assert shutil.which("ffmpeg") and shutil.which("ffprobe")
        file = tmp_path / "movie.mp4"
        await create_mp4_fixture(file, "green")
        payload, mime, suffix = file.read_bytes(), "video/mp4", "mp4"
    else:
        payload, mime, suffix = (
            b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n",
            "application/pdf",
            "pdf",
        )
    fake = FakeTelegram()
    app = bot_pipeline(
        lambda _req: httpx.Response(200, headers={"content-type": mime}, content=payload), fake
    )
    request_id = await app.accept(f"https://media.example/file.{suffix}")
    await app.download_all(request_id)
    assert (await app.rows(request_id))["request"].status == "completed"
    delivery_id = await app.queue_delivery(request_id)
    await app.send_one()
    delivery, items, job = await app.delivery_rows(delivery_id)
    assert delivery.status == "sent" and job.status == "succeeded"
    assert len(items) == 1 and items[0].status == "sent"
    assert fake.count(method) == 1
    body = next(body for name, body in fake.calls if name == method)
    assert b"777" in body and b"42" in body  # chat and reply target
    if kind == "video":
        assert b'name="width"\r\n\r\n16\r\n' in body
        assert b'name="height"\r\n\r\n16\r\n' in body
        assert b'name="duration"\r\n\r\n1\r\n' in body
    else:
        assert b'name="duration"' not in body


@pytest.mark.integration
@pytest.mark.asyncio
async def test_visual_collection_order_and_23_item_chunking(
    bot_pipeline: BotPipelineFactory,
) -> None:
    fake = FakeTelegram()

    def respond(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/gallery":
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                text=("".join(f'<img src="/{i}.png">' for i in range(1, 24))),
            )
        return httpx.Response(200, headers={"content-type": "image/png"}, content=PNG)

    app = bot_pipeline(respond, fake)
    request_id = await app.accept("https://media.example/gallery")
    await app.download_all(request_id)
    rows = await app.rows(request_id)
    assert rows["request"].status == "completed" and len(rows["assets"]) == 23
    assert [link.position for link in rows["links"]] == list(range(1, 24))
    delivery_id = await app.queue_delivery(request_id)
    await app.send_one()
    delivery, items, job = await app.delivery_rows(delivery_id)
    assert delivery.status == "sent" and job.status == "succeeded"
    assert [item.position for item in items] == list(range(1, 24))
    groups = [body for name, body in fake.calls if name == "sendMediaGroup"]
    assert [len(re.findall(rb"attach://file\d+", body)) for body in groups] == [10, 10, 3]
    assert all(group.count(b"https://media.example/gallery") == 1 for group in groups)
    assert all(item.status == "sent" for item in items)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_partial_group_retry_skips_sent_items(bot_pipeline: BotPipelineFactory) -> None:
    fake = FakeTelegram()
    fake.failures["sendMediaGroup"] = [200, 503]

    def respond(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/gallery":
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                text=("".join(f'<img src="/{i}.png">' for i in range(1, 14))),
            )
        return httpx.Response(200, headers={"content-type": "image/png"}, content=PNG)

    app = bot_pipeline(respond, fake)
    request_id = await app.accept("https://media.example/gallery")
    await app.download_all(request_id)
    delivery_id = await app.queue_delivery(request_id)
    await app.send_one()
    delivery, items, job = await app.delivery_rows(delivery_id)
    assert job.status == "retry_wait" and delivery.status != "failed"
    assert [item.status for item in items].count("sent") == 10
    await app.retry_now(job.id)
    await app.send_one()
    delivery, items, job = await app.delivery_rows(delivery_id)
    assert delivery.status == "sent" and job.status == "succeeded"
    assert all(item.status == "sent" for item in items)
    groups = [body for name, body in fake.calls if name == "sendMediaGroup"]
    assert [len(re.findall(rb"attach://file\d+", body)) for body in groups] == [10, 3, 3]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_delivery_reentry_does_not_send_again(bot_pipeline: BotPipelineFactory) -> None:
    fake = FakeTelegram()
    app = bot_pipeline(
        lambda _req: httpx.Response(200, headers={"content-type": "image/png"}, content=PNG), fake
    )
    request_id = await app.accept("https://media.example/reentry.png")
    await app.download_all(request_id)
    delivery_id = await app.queue_delivery(request_id)
    await app.send_one()
    delivery, _items, job = await app.delivery_rows(delivery_id)
    assert delivery.status == "sent"
    async with app.sessions() as session:
        async with session.begin():
            row = await session.get(JobRow, job.id)
            assert row is not None
            row.status = "retry_wait"  # simulate lease reentry after a successful send
            row.available_at = datetime.now(UTC)
    await app.send_one()
    assert fake.count("sendPhoto") == 1


@pytest.mark.integration
@pytest.mark.asyncio
async def test_three_urls_and_cancel(bot_pipeline: BotPipelineFactory) -> None:
    fake = FakeTelegram()
    app = bot_pipeline(
        lambda _req: httpx.Response(200, headers={"content-type": "image/png"}, content=PNG), fake
    )
    text = " ".join(f"https://media.example/{i}.png" for i in range(1, 4))
    request_id = await app.accept(text)
    rows = await app.rows(request_id)
    assert len(rows["items"]) == 3
    await app.download_all(request_id)
    assert (await app.rows(request_id))["request"].status == "completed"
    delivery_id = await app.queue_delivery(request_id)
    await app.send_one()
    delivery, items, _job = await app.delivery_rows(delivery_id)
    assert delivery.status == "sent" and [item.position for item in items] == [1, 2, 3]
    assert fake.count("sendMediaGroup") == 1
    group = next(body for name, body in fake.calls if name == "sendMediaGroup")
    for i, item in enumerate(items, 1):
        url = f"https://media.example/{i}.png"
        assert f'Источник: <a href="{url}">' in (item.caption or "")
        assert group.count(url.encode()) == 1

    active_id = await app.accept("https://media.example/cancel.png")
    cancel_update = parse_update(
        {
            "update_id": uuid.uuid4().int % 1_000_000_000_000,
            "message": {
                "message_id": 43,
                "chat": {"id": 777, "type": "private"},
                "from": {"id": 888, "is_bot": False, "first_name": "Test"},
                "text": "/cancel",
            },
        }
    )
    await app.router.handle(cancel_update)
    async with app.sessions() as session:
        async with session.begin():
            await app.delivery_reconciler.reconcile(session)
    async with app.sessions() as session:
        request = await session.get(DownloadRequestRow, active_id)
        assert request is not None and request.status == "cancelled"
        jobs = (
            (
                await session.execute(
                    select(JobRow).where(JobRow.request_id == active_id, JobRow.type == "download")
                )
            )
            .scalars()
            .all()
        )
        assert jobs and all(job.status == "cancelled" for job in jobs)
        delivery = (
            await session.execute(
                select(DeliveryRow).where(DeliveryRow.download_request_id == active_id)
            )
        ).scalar_one()
        assert delivery.status == "cancelled"


@pytest.mark.integration
@pytest.mark.parametrize("size", [100, 1000])
async def test_polling_burst_persists_backlog_and_checkpoint(
    bot_pipeline: BotPipelineFactory, size: int
) -> None:
    fake = FakeTelegram()
    app = bot_pipeline(lambda _req: httpx.Response(404), fake)
    bot_key = uuid.uuid4().hex
    base = 10**12 + uuid.uuid4().int % 10**12
    fake.updates = [
        {
            "update_id": base + i,
            "message": {
                "message_id": i + 1,
                "chat": {"id": (i % 10) + 1, "type": "private"},
                "from": {"id": (i % 10) + 1, "is_bot": False, "first_name": "Burst"},
                "text": "https://media.example/file.png",
            },
        }
        for i in reversed(range(size))
    ]
    fake.updates.extend(fake.updates[::11])
    ingress = TelegramIngress(app.sessions, app.job_service, bot_key=bot_key)

    async def accept(update: TelegramUpdate) -> None:
        await ingress.accept(update)
        if update.update_id == base + size - 1:
            poller.stop()

    poller = TelegramPollingService(app.gateway, accept, initial_offset=base)
    await asyncio.wait_for(poller.run(), timeout=60)
    await poller.check_readiness()
    assert fake.count("setMyCommands") == 1
    assert {"help", "start", "file__on", "file__off", "extra"} <= {
        entry["command"] for entry in fake.commands
    }
    async with app.sessions() as session:
        rows = (
            (
                await session.execute(
                    select(TelegramUpdateRow).where(
                        TelegramUpdateRow.update_id >= base,
                        TelegramUpdateRow.update_id < base + size,
                    )
                )
            )
            .scalars()
            .all()
        )
        backlog = (
            (
                await session.execute(
                    select(JobRow).where(
                        JobRow.idempotency_key.like(f"telegram_update:{bot_key}:%")
                    )
                )
            )
            .scalars()
            .all()
        )
    assert len(rows) == len(backlog) == size
    assert all(row.status == "received" for row in rows)
    assert all(job.status == "pending" for job in backlog)
    restarted = TelegramIngress(app.sessions, app.job_service, bot_key=bot_key)
    assert await restarted.initial_offset() == base + size
    await restarted.accept(parse_update(fake.updates[0]))
    assert await restarted.initial_offset() == base + size


@pytest.mark.integration
async def test_polling_retries_without_advancing_offset_when_postgres_fails(
    bot_pipeline: BotPipelineFactory,
) -> None:
    url = os.getenv("MYBOTS_TEST_DATABASE_URL")
    assert url is not None
    unavailable = create_async_engine(make_url(url).set(database=f"absent_{uuid.uuid4().hex}"))
    fake = FakeTelegram()
    app = bot_pipeline(lambda _req: httpx.Response(404), fake)
    bot_key = uuid.uuid4().hex
    update_id = 2 * 10**12 + uuid.uuid4().int % 10**12
    fake.updates = [{"update_id": update_id}]
    healthy = TelegramIngress(app.sessions, app.job_service, bot_key=bot_key)
    broken = TelegramIngress(async_sessionmaker(unavailable), app.job_service, bot_key=bot_key)
    seen: list[int] = []

    async def accept(update: TelegramUpdate) -> None:
        seen.append(update.update_id)
        if len(seen) == 1:
            await broken.accept(update)
        await healthy.accept(update)
        poller.stop()

    poller = TelegramPollingService(app.gateway, accept, initial_offset=update_id)
    try:
        await asyncio.wait_for(poller.run(), timeout=10)
        assert seen == [update_id, update_id]
        assert fake.count("getUpdates") == 2
        assert await healthy.initial_offset() == update_id + 1
    finally:
        await unavailable.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_command_answer_is_durable_across_retry(bot_pipeline: BotPipelineFactory) -> None:
    fake = FakeTelegram()
    fake.failures["sendMessage"] = [503]
    app = bot_pipeline(lambda _req: httpx.Response(404), fake)
    update_id = uuid.uuid4().int % 1_000_000_000_000
    update = parse_update(
        {
            "update_id": update_id,
            "message": {
                "message_id": 41,
                "chat": {"id": 777, "type": "private"},
                "from": {"id": 888, "is_bot": False, "first_name": "Test"},
                "text": "/help",
            },
        }
    )
    await app.router.handle(update)
    await app.router.handle(update)
    assert fake.count("sendMessage") == 0
    async with app.sessions.begin() as session:
        delivery = (
            await session.execute(
                select(DeliveryRow).where(
                    DeliveryRow.idempotency_key == f"telegram_response:default:{update_id}"
                )
            )
        ).scalar_one()
        assert delivery.job_id is not None
        job = await session.get(JobRow, delivery.job_id)
        assert job is not None
        job.queue_name = app.queue
    await app.send_one()
    assert (await app.delivery_rows(delivery.id))[2].status == "retry_wait"
    await app.retry_now(job.id)
    await app.send_one()
    saved, _items, sent_job = await app.delivery_rows(delivery.id)
    assert saved.status == "sent" and saved.telegram_message_id is not None
    assert sent_job.status == "succeeded" and fake.count("sendMessage") == 2


@pytest.mark.integration
@pytest.mark.asyncio
async def test_ambiguous_media_group_is_recorded_without_resending(
    bot_pipeline: BotPipelineFactory,
) -> None:
    fake = FakeTelegram()
    fake.lose_response.add("sendMediaGroup")
    app = bot_pipeline(
        lambda _req: httpx.Response(200, headers={"content-type": "image/png"}, content=PNG), fake
    )
    request_id = await app.accept(
        "https://media.example/first.png https://media.example/second.png"
    )
    await app.download_all(request_id)
    delivery_id = await app.queue_delivery(request_id)
    await app.send_one()
    delivery, items, job = await app.delivery_rows(delivery_id)
    assert delivery.last_error_code == "telegram_send_ambiguous" and job.status == "failed"
    assert all(item.telegram_message_id is None and item.send_started_at for item in items)
    async with app.sessions.begin() as session:
        row = await session.get_one(JobRow, job.id)
        row.status = "pending"
        row.available_at = datetime.now(UTC)
    await app.send_one()
    assert fake.count("sendMediaGroup") == 1


@pytest.mark.integration
@pytest.mark.asyncio
async def test_retry_exhaustion_marks_delivery_and_items_failed(
    bot_pipeline: BotPipelineFactory,
) -> None:
    fake = FakeTelegram()
    fake.failures["sendPhoto"] = [503, 503]
    app = bot_pipeline(
        lambda _req: httpx.Response(200, headers={"content-type": "image/png"}, content=PNG), fake
    )
    request_id = await app.accept("https://media.example/exhaust-telegram.png")
    await app.download_all(request_id)
    delivery_id = await app.queue_delivery(request_id, max_attempts=2)
    await app.send_one()
    delivery, items, job = await app.delivery_rows(delivery_id)
    assert delivery.status != "failed" and job.status == "retry_wait"
    assert items[0].status != "failed"
    await app.retry_now(job.id)
    await app.send_one()
    delivery, items, job = await app.delivery_rows(delivery_id)
    assert delivery.status == "failed" and job.status == "failed"
    assert items[0].status == "failed"


@pytest.mark.integration
@pytest.mark.asyncio
async def test_permanent_error_preserves_already_sent_group(
    bot_pipeline: BotPipelineFactory,
) -> None:
    fake = FakeTelegram()
    fake.failures["sendMediaGroup"] = [200, 403]

    def respond(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/gallery":
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                text=("".join(f'<img src="/{i}.png">' for i in range(1, 14))),
            )
        return httpx.Response(200, headers={"content-type": "image/png"}, content=PNG)

    app = bot_pipeline(respond, fake)
    request_id = await app.accept("https://media.example/gallery")
    await app.download_all(request_id)
    delivery_id = await app.queue_delivery(request_id)
    await app.send_one()
    delivery, items, job = await app.delivery_rows(delivery_id)
    assert delivery.status == "failed" and job.status == "failed"
    assert [item.status for item in items] == ["sent"] * 10 + ["failed"] * 3
    assert fake.count("sendMediaGroup") == 2


@pytest.mark.integration
@pytest.mark.asyncio
async def test_media_group_reentry_does_not_resend(bot_pipeline: BotPipelineFactory) -> None:
    fake = FakeTelegram()

    def respond(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/gallery":
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                text='<img src="/1.png"><img src="/2.png">',
            )
        return httpx.Response(200, headers={"content-type": "image/png"}, content=PNG)

    app = bot_pipeline(respond, fake)
    request_id = await app.accept("https://media.example/gallery")
    await app.download_all(request_id)
    delivery_id = await app.queue_delivery(request_id)
    await app.send_one()
    delivery, _items, job = await app.delivery_rows(delivery_id)
    assert delivery.status == "sent"
    async with app.sessions() as session:
        async with session.begin():
            row = await session.get(JobRow, job.id)
            assert row is not None
            row.status = "retry_wait"
            row.available_at = datetime.now(UTC)
    await app.send_one()
    assert fake.count("sendMediaGroup") == 1


@pytest.mark.integration
@pytest.mark.asyncio
async def test_missing_local_asset_fails_delivery_without_upload(
    bot_pipeline: BotPipelineFactory,
) -> None:
    fake = FakeTelegram()
    app = bot_pipeline(
        lambda _req: httpx.Response(200, headers={"content-type": "image/png"}, content=PNG),
        fake,
    )
    request_id = await app.accept("https://media.example/deleted-before-delivery.png")
    await app.download_all(request_id)
    assets = (await app.rows(request_id))["assets"]
    assert len(assets) == 1
    app.storage.resolve_path(assets[0].storage_key).unlink()

    delivery_id = await app.queue_delivery(request_id)
    await app.send_one()

    delivery, items, job = await app.delivery_rows(delivery_id)
    assert delivery.status == "failed" and job.status == "failed"
    assert len(items) == 1 and items[0].status == "failed"
    assert fake.count("sendPhoto") == 0


@pytest.mark.integration
@pytest.mark.asyncio
async def test_failed_download_sends_terminal_failure_response(
    bot_pipeline: BotPipelineFactory,
) -> None:
    fake = FakeTelegram()
    app = bot_pipeline(lambda _req: httpx.Response(404), fake)
    request_id = await app.accept("https://media.example/missing.png")
    await app.download_all(request_id)
    assert (await app.rows(request_id))["request"].status == "failed"
    delivery_id = await app.queue_delivery(request_id)
    await app.send_one()
    delivery, items, job = await app.delivery_rows(delivery_id)
    assert delivery.status == "sent" and job.status == "succeeded" and not items
    assert fake.count("sendMessage") == 1
    body = json.loads(next(data for method, data in fake.calls if method == "sendMessage"))
    assert 'Источник: <a href="https://media.example/missing.png">' in body["text"]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_failure_response_403_is_permanent(bot_pipeline: BotPipelineFactory) -> None:
    fake = FakeTelegram()
    fake.failures["sendMessage"] = [403]
    app = bot_pipeline(lambda _req: httpx.Response(404), fake)
    request_id = await app.accept("https://media.example/missing.png")
    await app.download_all(request_id)
    delivery_id = await app.queue_delivery(request_id)
    await app.send_one()
    delivery, _items, job = await app.delivery_rows(delivery_id)
    assert delivery.status == "failed" and job.status == "failed"
    assert fake.count("sendMessage") == 1


@pytest.mark.integration
@pytest.mark.asyncio
async def test_mixed_collection_preserves_valid_telegram_order(
    bot_pipeline: BotPipelineFactory, tmp_path: Path
) -> None:
    assert shutil.which("ffmpeg") and shutil.which("ffprobe")
    video = tmp_path / "mixed.mp4"
    audio = tmp_path / "mixed.mp3"
    await create_mp4_fixture(video, "yellow")
    process = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-v",
        "error",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:duration=0.2",
        "-q:a",
        "9",
        "-y",
        str(audio),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    _stdout, stderr = await process.communicate()
    assert process.returncode == 0, stderr.decode(errors="replace")
    pdf = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n"
    fixtures = {
        "/1.png": ("image/png", PNG),
        "/2.mp4": ("video/mp4", video.read_bytes()),
        "/3.mp3": ("audio/mpeg", audio.read_bytes()),
        "/4.png": ("image/png", PNG),
        "/5.pdf": ("application/pdf", pdf),
    }

    def respond(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/mixed":
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                text=(
                    '<img src="/1.png"><video src="/2.mp4"></video>'
                    '<audio src="/3.mp3"></audio><img src="/4.png">'
                    '<a href="/5.pdf">PDF</a>'
                ),
            )
        mime, payload = fixtures[req.url.path]
        return httpx.Response(200, headers={"content-type": mime}, content=payload)

    fake = FakeTelegram()
    app = bot_pipeline(respond, fake, max_upload_bytes=100_000)
    request_id = await app.accept("https://media.example/mixed")
    await app.download_all(request_id)
    rows = await app.rows(request_id)
    assert rows["request"].status == "completed" and len(rows["assets"]) == 5
    # Files converted by previous versions can lack a stored MIME type.
    async with app.sessions.begin() as db:
        for asset in rows["assets"]:
            if asset.media_kind == "audio":
                (await db.get_one(MediaAssetRow, asset.id)).mime_type = None
    delivery_id = await app.queue_delivery(request_id)
    await app.send_one()
    delivery, items, job = await app.delivery_rows(delivery_id)
    assert delivery.status == "sent" and job.status == "succeeded"
    assert [item.position for item in items] == [1, 2, 3, 4, 5]
    sends = [
        name for name, _body in fake.calls if name.startswith("send") and name != "sendMessage"
    ]
    assert sends == ["sendMediaGroup", "sendAudio", "sendPhoto", "sendDocument"]
    group = next(body for name, body in fake.calls if name == "sendMediaGroup")
    assert b'"width": 16' in group and b'"height": 16' in group and b'"duration": 1' in group
    for method, body in fake.calls:
        if method in sends:
            assert body.count(b"https://media.example/mixed") == 1
