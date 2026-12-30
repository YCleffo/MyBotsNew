"""Bot-only production mode, with a real database and isolated Telegram transport."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import select, text

from mybots.config import load_settings
from mybots.db.models.delivery import DeliveryRow
from mybots.db.models.downloads import DownloadRequestRow
from mybots.db.models.jobs import JobRow
from mybots.db.models.media import MediaAssetRow
from mybots.db.models.telegram import TelegramActionTokenRow
from mybots.storage.transient import release_transient
from mybots.telegram.models import parse_update
from tests.e2e import test_telegram_pipeline as telegram
from tests.e2e.test_channels import Channels, answer, message
from tests.e2e.test_circles import NoteTelegram
from tests.integration.test_media_pipeline_e2e import PNG

bot_pipeline = telegram.bot_pipeline
pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def only(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("APP_TELEGRAM_ONLY", "true")
    monkeypatch.setenv("WEBAPP_ENABLED", "true")
    load_settings.cache_clear()
    yield
    load_settings.cache_clear()


class TelegramOnly(Channels):
    def respond(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/getChatMenuButton"):
            return httpx.Response(
                200,
                json={
                    "ok": True,
                    "result": {
                        "type": "web_app",
                        "web_app": {"url": "https://old.example/"},
                    },
                },
            )
        return super().respond(request)


async def submitted(app: telegram.BotPipeline, owner: int, body: str) -> UUID:
    uid = await message(app, owner, body)
    async with app.sessions() as db:
        result = await db.scalar(
            select(DownloadRequestRow.id).where(DownloadRequestRow.telegram_update_id == uid)
        )
        assert result is not None
        return result


async def test_menu_commands_group_and_audio_import(
    bot_pipeline: telegram.BotPipelineFactory,
) -> None:
    fake = TelegramOnly()
    fake.commands.extend(
        [
            {"command": name, "description": "Old"}
            for name in ("app", "miniapp", "save", "gallery", "browser")
        ]
    )
    app = bot_pipeline(lambda _: httpx.Response(404), fake)
    await app.gateway.sync_private_commands()
    names = {c["command"] for c in fake.commands}
    assert {"extra", "bind", "circle", "audio", "mirrors"} <= names
    assert not names & {
        "app",
        "miniapp",
        "save",
        "gallery",
        "browser",
        "upload",
        "settings",
        "remux",
    }
    button = next(
        json.loads(body)["menu_button"]
        for method, body in fake.calls
        if method == "setChatMenuButton"
    )
    assert json.loads(button) == {"type": "commands"}
    owner = uuid4().int % 10**10 + 10000
    help_text = await answer(app, await message(app, owner, "/start"))
    assert "/bind" in help_text and "/gallery" not in help_text and "/app" not in help_text
    for cmd in ("/app", "/web", "/get_1", "/gallery", "/save", "/mon", "/remux"):
        assert "отключена" in await answer(app, await message(app, owner, cmd))
    for private in (True, False):
        uid = uuid4().int % 10**12
        await app.router.handle(
            parse_update(
                {
                    "update_id": uid,
                    "message": {
                        "message_id": 42,
                        "chat": {
                            "id": owner if private else -1001,
                            "type": "private" if private else "group",
                        },
                        "from": {"id": owner, "first_name": "Test"},
                        **(
                            {"voice": {"file_id": "voice-id"}}
                            if private
                            else {"text": "https://media.example/group.png"}
                        ),
                    },
                }
            )
        )
        async with app.sessions() as db:
            assert not await db.scalar(
                select(DownloadRequestRow.id).where(DownloadRequestRow.telegram_update_id == uid)
            )
            if private:
                assert "Пришлите ссылку" in await answer(app, uid)
            else:
                assert not await db.scalar(
                    select(JobRow.id).where(
                        JobRow.idempotency_key == f"telegram_response:default:{uid}"
                    )
                )
    assert not fake.count("getFile")


@pytest.mark.parametrize("fail", [False, True])
async def test_release_album_after_delivery_and_copy(
    bot_pipeline: telegram.BotPipelineFactory, tmp_path: Path, fail: bool
) -> None:
    fake = TelegramOnly()
    app = bot_pipeline(
        lambda _: httpx.Response(200, headers={"content-type": "image/png"}, content=PNG), fake
    )
    owner = uuid4().int % 10**10 + 10000
    await message(app, owner, "/bind web @a_public")
    await message(app, owner, "/mirroron web")
    saved = tmp_path / "media" / "assets" / "old"
    saved.parent.mkdir(parents=True)
    saved.write_bytes(b"before")
    urls = "https://media.example/one.png https://media.example/two.png"
    request = await submitted(app, owner, urls)
    await app.download_all(request)
    delivery = await app.queue_delivery(request)
    _, items, _ = await app.delivery_rows(delivery)
    assert len(items) == 2
    await release_transient(app.sessions, app.storage, request)
    async with app.sessions() as db:
        assets = [await db.get_one(MediaAssetRow, item.asset_id) for item in items]
        paths = [app.storage.resolve_path(a.storage_key) for a in assets]
        assert all(p.is_file() and tmp_path / "tmp" in p.parents for p in paths)
    if fail:
        fake.failures["sendMediaGroup"] = [400]
    await app.send_one()
    result, _, job = await app.delivery_rows(delivery)
    if fail:
        assert result.status == job.status == "failed"
        await release_transient(app.sessions, app.storage)
    else:
        assert result.status == "sent" and job.status == "succeeded"
    assert saved.read_bytes() == b"before" and all(not path.exists() for path in paths)
    async with app.sessions.begin() as db:
        for asset in assets:
            row = await db.get_one(MediaAssetRow, asset.id)
            assert row.state == "deleted" and row.deleted_at
            assert not await db.scalar(
                text("SELECT 1 FROM gallery.entries WHERE asset_id=:aid"), {"aid": asset.id}
            )
        if fail:
            return
        mirror = (
            await db.execute(
                select(DeliveryRow).where(
                    DeliveryRow.target_kind == "mirror",
                    DeliveryRow.user_id == result.user_id,
                )
            )
        ).scalar_one()
        (await db.get_one(JobRow, mirror.job_id)).queue_name = app.queue
    await app.send_one()
    assert fake.count("copyMessages") == 1
    assert all("Источник:" in (item.caption or "") for item in items)


async def test_retry_keeps_only_its_own_file(bot_pipeline: telegram.BotPipelineFactory) -> None:
    fake = TelegramOnly()
    app = bot_pipeline(
        lambda _: httpx.Response(200, headers={"content-type": "image/png"}, content=PNG), fake
    )
    owner = uuid4().int % 10**10 + 10000
    url = f"https://media.example/{uuid4().hex}.png"
    request = await submitted(app, owner, url)
    await app.download_all(request)
    delivery = await app.queue_delivery(request)
    fake.failures["sendPhoto"] = [429]
    await app.send_one()
    _, items, job = await app.delivery_rows(delivery)
    assert job.status == "retry_wait"
    async with app.sessions.begin() as db:
        (await db.get_one(JobRow, job.id)).available_at = datetime.now(UTC) + timedelta(hours=1)
        asset = await db.get_one(MediaAssetRow, items[0].asset_id)
        path = app.storage.resolve_path(asset.storage_key)
    await release_transient(app.sessions, app.storage, request)
    assert path.is_file()
    other = await submitted(app, owner + 1, url)
    await app.download_all(other)
    second = await app.queue_delivery(other)
    await app.send_one()
    sent, other_items, _ = await app.delivery_rows(second)
    assert sent.status == "sent" and items[0].asset_id != other_items[0].asset_id
    assert path.is_file()
    await app.retry_now(job.id)
    await app.send_one()
    assert (await app.delivery_rows(delivery))[0].status == "sent"
    assert not path.exists() and fake.count("sendPhoto") == 3


class VideoTelegram(NoteTelegram):
    def _message(self) -> dict[str, object]:
        self.next_message_id += 1
        return {"message_id": self.next_message_id, "video": {"file_id": "source-video"}}


async def test_buttons_after_cleanup(
    bot_pipeline: telegram.BotPipelineFactory, tmp_path: Path
) -> None:
    video = tmp_path / "test.mp4"
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-v",
        "error",
        "-f",
        "lavfi",
        "-i",
        "color=c=blue:s=64x64:r=5",
        "-f",
        "lavfi",
        "-i",
        "anullsrc",
        "-t",
        "1",
        "-c:v",
        "libx264",
        "-c:a",
        "aac",
        str(video),
    )
    assert await proc.wait() == 0
    fake = VideoTelegram(video.read_bytes())
    app = bot_pipeline(
        lambda _: httpx.Response(200, headers={"content-type": "video/mp4"}, content=fake.video),
        fake,
        max_upload_bytes=100000,
    )
    owner = uuid4().int % 10**10 + 10000
    url = f"https://media.example/{uuid4().hex}.mp4"
    request = await submitted(app, owner, url)
    await app.download_all(request)
    delivery = await app.queue_delivery(request)
    await app.send_one()
    result, items, _ = await app.delivery_rows(delivery)
    assert result.status == "sent" and len(items) == 1
    for action in ("video_note", "audio"):
        async with app.sessions() as db:
            assert (await db.get_one(MediaAssetRow, items[0].asset_id)).state == "deleted"
            token = await db.scalar(
                select(TelegramActionTokenRow.token).where(
                    TelegramActionTokenRow.delivery_id == delivery,
                    TelegramActionTokenRow.action_kind == action,
                )
            )
            assert token
        callback = uuid4().hex
        await app.router.handle(
            parse_update(
                {
                    "update_id": uuid4().int % 10**12,
                    "callback_query": {
                        "id": callback,
                        "from": {"id": owner, "first_name": "Test"},
                        "message": {
                            "message_id": items[0].telegram_message_id,
                            "chat": {"id": owner, "type": "private"},
                        },
                        "data": f"act:{token}",
                    },
                }
            )
        )
        key = "note:callback:" if action == "video_note" else "audio_send:"
        async with app.sessions.begin() as db:
            job = await db.scalar(select(JobRow).where(JobRow.idempotency_key == key + callback))
            assert job and job.resource_class == "cpu"
            job.queue_name = app.queue
        await app.run_telegram_job(job.type)
        method = "sendVideoNote" if action == "video_note" else "sendAudio"
        assert fake.count(method) == 1
        assert url.encode() in next(body for name, body in fake.calls if name == method)
        assert not any(p.is_file() for p in app.storage.transient_root.rglob("*"))
    assert fake.count("getFile") == 2 and not app.storage.root.exists()
