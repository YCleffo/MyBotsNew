"""Durable video-note requests with real FFmpeg and a local fake Telegram transport."""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import select

from mybots.db.models.delivery import DeliveryRow
from mybots.db.models.jobs import JobRow
from mybots.db.models.telegram import TelegramActionTokenRow
from mybots.telegram.models import parse_update
from tests.e2e import test_telegram_pipeline as telegram
from tests.integration.test_media_pipeline_e2e import create_mp4_fixture

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
bot_pipeline = telegram.bot_pipeline


class NoteTelegram(telegram.FakeTelegram):
    def __init__(self, video: bytes) -> None:
        super().__init__()
        self.video = video

    def respond(self, request: httpx.Request) -> httpx.Response:
        response = super().respond(request)
        if not response.is_success:
            return response
        method = request.url.path.rsplit("/", 1)[-1]
        if method == "getFile":
            assert json.loads(request.content) == {"file_id": "source-video"}
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "result": {"file_path": "videos/sample.mp4", "file_size": len(self.video)},
                },
            )
        if method == "sample.mp4":
            assert request.method == "GET" and request.url.path.endswith("/videos/sample.mp4")
            return httpx.Response(200, content=self.video, headers={"content-type": "video/mp4"})
        if method == "sendVideoNote":
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "result": {
                        "message_id": self.next_message_id,
                        "video_note": {"file_id": "sent-note", "file_unique_id": "sent-id"},
                    },
                },
            )
        return response


@pytest.fixture
async def circle_app(
    bot_pipeline: telegram.BotPipelineFactory, tmp_path: Path
) -> telegram.BotPipeline:
    path = tmp_path / "input.mp4"
    await create_mp4_fixture(path, "blue")
    video = path.read_bytes()
    return bot_pipeline(
        lambda _request: httpx.Response(200, headers={"content-type": "video/mp4"}, content=video),
        NoteTelegram(video),
        max_upload_bytes=100_000,
    )


async def _queue_by_key(app: telegram.BotPipeline, key: str) -> UUID:
    async with app.sessions.begin() as session:
        delivery = (
            await session.execute(select(DeliveryRow).where(DeliveryRow.idempotency_key == key))
        ).scalar_one()
        assert delivery.status == "queued" and delivery.job_id is not None
        job = await session.get_one(JobRow, delivery.job_id)
        assert job.type == "delivery"
        job.queue_name = app.queue
        return delivery.id


async def _assert_sent(app: telegram.BotPipeline, delivery_id: UUID, reply_id: int) -> JobRow:
    delivery, _, job = await app.delivery_rows(delivery_id)
    assert delivery.kind == "video_note" and delivery.status == "sent"
    assert delivery.telegram_message_id is not None and delivery.reply_to_message_id == reply_id
    assert job.resource_class == "cpu" and job.status == "succeeded"
    assert job.payload["video_note"] is True
    uploads = [body for method, body in app.fake.calls if method == "sendVideoNote"]
    assert len(uploads) == 1
    upload = uploads[0]
    assert b'name="video_note"' in upload and b'name="caption"' not in upload
    assert b"ftyp" in upload and b"avc1" in upload
    assert f'"message_id": {reply_id}'.encode() in upload
    assert not list(app.storage.temp_root.glob("mybots-*"))
    return job


@pytest.mark.parametrize(
    ("body", "duration"),
    [
        ("/circle 0:00 1 {url}", 1),
        ("{url} @c", 60),
        ("{url} @circle 0:00 1 @s", 1),
        ("{url} кружок", 60),
        ("{url} /circle", 60),
    ],
)
async def test_circle_link_downloads_once_and_delivers_note(
    circle_app: telegram.BotPipeline, body: str, duration: int
) -> None:
    app = circle_app
    url = f"https://media.example/{uuid4().hex}.mp4"
    request_id = await app.accept(body.format(url=url))
    await app.download_all(request_id)
    delivery_id = await app.queue_delivery(request_id)
    await app.send_one()
    job = await _assert_sent(app, delivery_id, 42)
    upload = next(body for method, body in app.fake.calls if method == "sendVideoNote")
    assert b'name="reply_markup"' in upload and url.encode() in upload
    assert job.payload["start"] == 0 and job.payload["duration"] == duration
    _, items, _ = await app.delivery_rows(delivery_id)
    assert len(items) == 1 and items[0].status == "sent"
    assert items[0].telegram_file_id == "sent-note"
    assert str(items[0].asset_id) == job.payload["asset_id"]
    assert app.fake.count("sendVideo") == app.fake.count("getFile") == 0
    assert len(app.calls) == 2  # Resolver and one download.


async def test_circle_button_is_owned_and_reuses_delivered_asset(
    circle_app: telegram.BotPipeline,
) -> None:
    app = circle_app
    request_id = await app.accept(f"/video https://media.example/{uuid4().hex}.mp4")
    await app.download_all(request_id)
    original = await app.queue_delivery(request_id)
    await app.send_one()
    _, items, _ = await app.delivery_rows(original)
    reply_id = items[0].telegram_message_id
    assert reply_id is not None
    async with app.sessions() as session:
        token = (
            await session.execute(
                select(TelegramActionTokenRow.token).where(
                    TelegramActionTokenRow.delivery_id == original,
                    TelegramActionTokenRow.action_kind == "video_note",
                    TelegramActionTokenRow.asset_id == items[0].asset_id,
                )
            )
        ).scalar_one()
    callback_data = f"act:{token}"
    upload = next(body for method, body in app.fake.calls if method == "sendVideo")
    assert callback_data.encode() in upload
    downloads = list(app.calls)
    for sender in (889, 888):
        callback_id = uuid4().hex
        update = parse_update(
            {
                "update_id": uuid4().int % 1_000_000_000_000,
                "callback_query": {
                    "id": callback_id,
                    "from": {"id": sender, "first_name": "Test"},
                    "message": {"message_id": reply_id, "chat": {"id": 777, "type": "private"}},
                    "data": callback_data,
                },
            }
        )
        await app.router.handle(update)
        await app.router.handle(update)
        key = f"note:callback:{callback_id}"
        if sender != 888:
            async with app.sessions() as session:
                assert (
                    await session.scalar(
                        select(DeliveryRow.id).where(DeliveryRow.idempotency_key == key)
                    )
                    is None
                )
            assert app.fake.count("sendMessage") == 1
            continue
        delivery_id = await _queue_by_key(app, key)
        await app.send_one()
        job = await _assert_sent(app, delivery_id, reply_id)
        assert job.payload["original_id"] == str(original)
        assert job.payload["asset_id"] == str(items[0].asset_id)
    assert app.fake.count("answerCallbackQuery") == 2
    assert app.calls == downloads and app.fake.count("getFile") == 0


@pytest.mark.parametrize("mode", ["caption", "reply", "protected"])
async def test_circle_attached_video(circle_app: telegram.BotPipeline, mode: str) -> None:
    app = circle_app
    update_id = uuid4().int % 1_000_000_000_000
    video = {"video": {"file_id": "source-video", "file_size": 1000}}
    message: dict[str, object] = {
        "message_id": 52,
        "chat": {"id": 777, "type": "private"},
        "from": {"id": 888, "first_name": "Test"},
    }
    if mode == "caption":
        message.update(caption="/circle 0 1", **video)
    else:
        message.update(
            text="/circle 0 1",
            reply_to_message={**video, "has_protected_content": mode == "protected"},
        )
    update = parse_update({"update_id": update_id, "message": message})
    await app.router.handle(update)
    await app.router.handle(update)
    assert app.fake.count("getFile") == 0
    if mode == "protected":
        await _queue_by_key(app, f"telegram_response:default:{update_id}")
        await app.send_one()
        assert app.fake.count("sendMessage") == 1
        assert app.fake.count("getFile") == app.fake.count("sendVideoNote") == 0
        return
    delivery_id = await _queue_by_key(app, f"note:update:{update_id}")
    await app.send_one()
    job = await _assert_sent(app, delivery_id, 52)
    assert job.payload["update_id"] == update_id and job.payload["duration"] == 1
    assert "source-video" not in str(job.payload)
    assert app.fake.count("getFile") == app.fake.count("sample.mp4") == 1
    assert app.calls == []
