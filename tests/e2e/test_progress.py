"""Progress in private chats with PostgreSQL and an isolated Telegram transport."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import select, text

from mybots.config import load_settings
from mybots.db.models.jobs import JobRow
from mybots.telegram.models import parse_update
from mybots.telegram.progress import Notice, TelegramProgress
from tests.e2e import test_telegram_pipeline as telegram
from tests.e2e.test_channels import message
from tests.e2e.test_telegram_only import TelegramOnly, submitted
from tests.integration.test_media_pipeline_e2e import PNG
from tests.test_instagram_unit import FixtureRunner, photo

bot_pipeline = telegram.bot_pipeline
pytestmark = pytest.mark.integration


@pytest.fixture
def owner(monkeypatch: pytest.MonkeyPatch) -> Iterator[int]:
    uid = uuid4().int % 10**10 + 10000
    monkeypatch.setenv("APP_TELEGRAM_ONLY", "true")
    # Other integration tests may have left active requests in the shared DB.
    pending = TelegramProgress.pending

    async def for_owner(self: TelegramProgress) -> list[Notice]:
        return [n for n in await pending(self) if n.chat == uid]

    monkeypatch.setattr(TelegramProgress, "pending", for_owner)
    load_settings.cache_clear()
    yield uid
    load_settings.cache_clear()


@pytest.fixture
def app(owner: int, bot_pipeline: telegram.BotPipelineFactory) -> telegram.BotPipeline:
    instance = bot_pipeline(
        lambda _: httpx.Response(200, headers={"content-type": "image/png"}, content=PNG),
        TelegramOnly(),
    )
    instance.fake.next_message_id = 10000
    return instance


def watcher(app: telegram.BotPipeline) -> TelegramProgress:
    return TelegramProgress(app.sessions, app.gateway, app.job_service)


async def age(app: telegram.BotPipeline, rid: UUID, seconds: int = 10) -> None:
    async with app.sessions.begin() as db:
        await db.execute(
            text("""
        UPDATE delivery.deliveries SET created_at=now()-make_interval(secs=>:age)
        WHERE download_request_id=:rid
        """),
            {"rid": rid, "age": seconds},
        )


async def check_cleanup(app: telegram.BotPipeline, owner: int, mid: int) -> None:
    async with app.sessions.begin() as db:
        job = await db.scalar(
            select(JobRow).where(JobRow.idempotency_key == f"telegram_cleanup:{owner}:{mid}")
        )
        assert job is not None
        job.queue_name = app.queue
    await app.run_telegram_job("telegram_cleanup")
    method, data = app.fake.calls[-1]
    assert method == "deleteMessage"
    assert json.loads(data) == {"chat_id": owner, "message_id": mid}


async def test_single_silent_status_recovered_on_restart(
    app: telegram.BotPipeline, owner: int
) -> None:
    rid = await submitted(
        app, owner, "https://media.example/a.png?token=private https://media.example/b.png"
    )
    await age(app, rid, -60)
    live = watcher(app)
    await live.tick()
    assert app.fake.count("sendMessage") == 0
    await age(app, rid)
    await live.tick()
    method, data = app.fake.calls[-1]
    payload = json.loads(data)
    assert (
        method == "sendMessage" and payload["chat_id"] == owner and payload["disable_notification"]
    )
    assert "reply_parameters" not in payload and "private" not in payload["text"]
    assert str(rid)[-8:] in payload["text"] and "0 из 2" in payload["text"]
    mid = app.fake.next_message_id
    await live.tick()
    await watcher(app).tick()
    assert app.fake.count("sendMessage") == 1 and app.fake.count("editMessageText") == 0
    await app.download_all(rid)
    did = await app.queue_delivery(rid)
    await watcher(app).tick()
    method, data = app.fake.calls[-1]
    assert method == "editMessageText"
    edit = json.loads(data)
    assert edit["message_id"] == mid and edit["chat_id"] == owner
    assert "2 из 2" in edit["text"] and "Готовим к отправке" in edit["text"]
    await app.send_one()
    saved, _, _ = await app.delivery_rows(did)
    assert saved.status == "sent" and saved.response_metadata["progress_id"] == mid
    await watcher(app).tick()
    await check_cleanup(app, owner, mid)
    saved, _, _ = await app.delivery_rows(did)
    assert "progress_id" not in saved.response_metadata
    assert "progress_text" not in saved.response_metadata


async def test_cancel_removes_status(app: telegram.BotPipeline, owner: int) -> None:
    rid = await submitted(app, owner, "https://media.example/c.png")
    await age(app, rid)
    live = watcher(app)
    await live.tick()
    assert app.fake.count("sendMessage") == 1
    assert json.loads(app.fake.calls[-1][1])["text"] == "В очереди"
    mid = app.fake.next_message_id
    await message(app, owner, "/cancel")
    await live.tick()
    await check_cleanup(app, owner, mid)


@pytest.mark.parametrize("failure", [403, 429, None])
async def test_status_unavailable_does_not_prevent_delivery(
    app: telegram.BotPipeline, owner: int, failure: int | None
) -> None:
    rid = await submitted(app, owner, "https://media.example/d.png")
    await age(app, rid)
    if failure is None:
        app.fake.lose_response.add("sendMessage")
    else:
        app.fake.failures["sendMessage"] = [failure]
    live = watcher(app)
    await live.tick()
    await live.tick()
    assert app.fake.count("sendMessage") == 1
    await app.download_all(rid)
    did = await app.queue_delivery(rid)
    await app.send_one()
    await live.tick()
    saved, _, _ = await app.delivery_rows(did)
    assert saved.status == "sent"
    assert not live.tracked


async def test_album_counts_ready_files_and_keeps_sending_on_edit_error(
    bot_pipeline: telegram.BotPipelineFactory, owner: int
) -> None:
    key = uuid4().hex[:12]
    album = {
        "id": key,
        "_type": "playlist",
        "entries": [photo(f"{key}-{i}", f"photo-{i}") for i in range(3)],
    }
    fake = TelegramOnly()
    fake.next_message_id = 10000
    app = bot_pipeline(
        lambda _: httpx.Response(200, headers={"content-type": "image/png"}, content=PNG),
        fake,
        instagram_runner=FixtureRunner(album, album),
    )
    rid = await submitted(app, owner, f"https://www.instagram.com/p/{key}/")
    await age(app, rid)
    await app.download_all(rid)
    await app.run_one_asset()
    await watcher(app).tick()
    method, data = fake.calls[-1]
    assert method == "sendMessage"
    body = json.loads(data)["text"]
    assert body.startswith("Загружаем… Готово 1 из 3") and "Instagram" in body
    mid = fake.next_message_id
    await app.run_one_asset()
    fake.failures["editMessageText"] = [403]
    live = watcher(app)
    await live.tick()
    await app.run_one_asset()
    did = await app.queue_delivery(rid)
    await live.tick()
    assert fake.count("editMessageText") == fake.count("sendMessage") == 1
    await app.send_one()
    saved, _, _ = await app.delivery_rows(did)
    assert saved.status == "sent" and fake.count("sendMediaGroup") == 1
    await live.tick()
    await check_cleanup(app, owner, mid)


@pytest.mark.parametrize(
    ("command", "expected"),
    [("/help", None), ("/circle", "Готовим кружок…"), ("/song test", "Ищем трек…")],
)
async def test_only_slow_media_commands(
    app: telegram.BotPipeline, owner: int, command: str, expected: str | None
) -> None:
    if command == "/circle":
        await app.router.handle(
            parse_update(
                {
                    "update_id": uuid4().int % 10**12,
                    "message": {
                        "message_id": 51,
                        "from": {"id": owner, "first_name": "Test", "is_bot": False},
                        "chat": {"id": owner, "type": "private"},
                        "caption": command,
                        "video": {"file_id": "mock-video", "file_size": 1000},
                    },
                }
            )
        )
    else:
        await message(app, owner, command)
    async with app.sessions.begin() as db:
        await db.execute(
            text("""
        UPDATE delivery.deliveries SET created_at=now()-interval '10 seconds'
        WHERE telegram_chat_id=:owner
        """),
            {"owner": owner},
        )
    await watcher(app).tick()
    if expected is None:
        assert app.fake.count("sendMessage") == 0
    else:
        assert app.fake.count("sendMessage") == 1
        assert expected == json.loads(app.fake.calls[-1][1])["text"]


async def test_running_loop_edits_same_message_during_upload(
    app: telegram.BotPipeline, owner: int
) -> None:
    rid = await submitted(app, owner, "https://media.example/slow.png")
    await age(app, rid)
    posted = asyncio.Event()
    uploading = asyncio.Event()
    cleared = asyncio.Event()

    class ObservedProgress(TelegramProgress):
        async def tick(self) -> None:
            await super().tick()
            if self.tracked:
                posted.set()
            elif posted.is_set():
                cleared.set()
            if any(
                m == "editMessageText" and "Отправляем в Telegram" in json.loads(b)["text"]
                for m, b in app.fake.calls
            ):
                uploading.set()

    live = ObservedProgress(app.sessions, app.gateway, app.job_service)
    stop = asyncio.Event()
    loop = asyncio.create_task(live.run(stop))
    try:
        async with asyncio.timeout(15):
            await posted.wait()
            mid = app.fake.next_message_id
            await app.download_all(rid)
            did = await app.queue_delivery(rid)
            async with app.sessions.begin() as db:
                await app.delivery_repository.mark_sending(db, did)
            await uploading.wait()
            await app.send_one()
            await cleared.wait()
    finally:
        stop.set()
        await loop
    assert app.fake.count("sendMessage") == 1
    assert all(
        json.loads(b)["message_id"] == mid for m, b in app.fake.calls if m == "editMessageText"
    )
    await check_cleanup(app, owner, mid)
