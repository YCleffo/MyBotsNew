"""Bot-only production mode, with a real database and isolated Telegram transport."""

from __future__ import annotations

import asyncio
import json
import re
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
from mybots.media.ffmpeg import FfmpegRunner
from mybots.media.video import VideoEngine
from mybots.storage.transient import release_transient
from mybots.telegram.models import parse_update
from tests.e2e import test_telegram_pipeline as telegram
from tests.e2e.test_channels import Channels, answer, message
from tests.e2e.test_circles import NoteTelegram
from tests.integration.test_media_pipeline_e2e import PNG, create_mp4_fixture
from tests.test_instagram_unit import FixtureRunner, photo, video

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


@pytest.mark.parametrize(
    ("command", "files_default", "documents", "count"),
    [
        ("{url}", False, False, 3),
        ("{url} @file", False, True, 11),
        ("/file {url}", False, True, 3),
        ("{url}", True, True, 3),
        ("{url} @media", True, False, 11),
    ],
)
async def test_instagram_mixed_album_in_private_chat(
    bot_pipeline: telegram.BotPipelineFactory,
    tmp_path: Path,
    command: str,
    files_default: bool,
    documents: bool,
    count: int,
) -> None:
    shortcode = uuid4().hex[:12]
    url = f"https://www.instagram.com/p/{shortcode}/"
    movie = tmp_path / "clip.mp4"
    await create_mp4_fixture(movie, "blue")
    clip = await asyncio.to_thread(movie.read_bytes)
    info = {
        "id": shortcode,
        "_type": "playlist",
        "description": "Mixed album",
        "entries": [
            video(f"{shortcode}-{i}", acodec="none")
            if i % 2 == 0
            else photo(f"{shortcode}-{i}", f"image-{i}")
            for i in range(1, count + 1)
        ],
    }

    def respond(request: httpx.Request) -> httpx.Response:
        is_clip = request.url.path == "/clip-low.mp4"
        mime = "video/mp4" if is_clip else "image/png"
        if count == 11:
            mime = "application/octet-stream"
        return httpx.Response(200, headers={"content-type": mime}, content=clip if is_clip else PNG)

    fake = TelegramOnly()
    app = bot_pipeline(
        respond, fake, max_upload_bytes=100_000, instagram_runner=FixtureRunner(info, info)
    )
    app.handler.ffmpeg = FfmpegRunner()
    owner = uuid4().int % 10**10 + 10000
    if count == 11:
        await message(app, owner, "/bind_inst @a_public")
        await message(app, owner, "/mirroron inst")
    if files_default:
        await message(app, owner, "/file__on")
    request = await submitted(app, owner, command.format(url=url + "?img_index=2"))
    await app.download_all(request)
    for _ in range(count):
        await app.run_one_asset()
    delivery_id = await app.queue_delivery(request)
    await app.send_one()
    delivery, items, job = await app.delivery_rows(delivery_id)
    assert delivery.status == "sent" and job.status == "succeeded"
    assert job.payload["as_document"] is documents
    assert len(items) == count and all(i.status == "sent" for i in items)
    groups = [body for name, body in fake.calls if name == "sendMediaGroup"]
    assert not any(fake.count(m) for m in ("sendDocument", "sendVideo", "sendPhoto"))
    assert [body.count(b"attach://file") for body in groups] == ([9, 2] if count == 11 else [3])
    position = 0
    for body in groups:
        assert body.count(url.encode()) == 1
        fields = body.split(b'name="media"\r\n\r\n', 1)[1].split(b"\r\n", 1)[0]
        entries = json.loads(fields)
        assert "Источник" in entries[0]["caption"] and all("caption" not in e for e in entries[1:])
        for part, entry in enumerate(entries):
            position += 1
            is_video = position % 2 == 0
            assert entry["media"] == f"attach://file{part}"
            assert entry["type"] == ("document" if documents else "video" if is_video else "photo")
            assert ("duration" in entry) == (is_video and not documents)
            assert bool(entry.get("disable_content_type_detection")) is documents
            ext = "mp4" if is_video else "png"
            assert f'filename="instagram_{position:02d}.{ext}"'.encode() in body
        if documents:
            assert body.count(clip) == len(re.findall(rb'filename="instagram_\d+\.mp4"', body))
    async with app.sessions() as db:
        saved = await db.scalar(
            text("SELECT send_as_document_by_default FROM core.user_settings WHERE user_id=:uid"),
            {"uid": delivery.user_id},
        )
        assert saved is files_default
    if count == 11:
        async with app.sessions.begin() as db:
            mirror = (
                await db.execute(
                    select(DeliveryRow).where(
                        DeliveryRow.target_kind == "mirror", DeliveryRow.user_id == delivery.user_id
                    )
                )
            ).scalar_one()
            copy_job = await db.get_one(JobRow, mirror.job_id)
            copy_job.queue_name = app.queue
        # The album actions and the channel copy are independent delivery jobs.
        await app.send_one()
        await app.send_one()
        copies = [json.loads(body) for name, body in fake.calls if name == "copyMessages"]
        assert len(copies) == 1
        assert copies[0]["message_ids"] == [item.telegram_message_id for item in items]
        assert not copies[0].get("remove_caption")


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
    unchanged = False

    def respond(self, request: httpx.Request) -> httpx.Response:
        response = super().respond(request)
        if self.unchanged and request.url.path.endswith("/editMessageReplyMarkup"):
            return httpx.Response(
                400,
                json={
                    "ok": False,
                    "description": "Bad Request: message is not modified: already applied",
                },
            )
        return response

    def _message(self) -> dict[str, object]:
        self.next_message_id += 1
        return {"message_id": self.next_message_id, "video": {"file_id": "source-video"}}


async def tap(app: telegram.BotPipeline, owner: int, mid: int, token: str) -> str:
    callback = uuid4().hex
    await app.router.handle(
        parse_update(
            {
                "update_id": uuid4().int % 10**12,
                "callback_query": {
                    "id": callback,
                    "from": {"id": owner, "first_name": "Test"},
                    "message": {"message_id": mid, "chat": {"id": owner, "type": "private"}},
                    "data": f"act:{token}",
                },
            }
        )
    )
    return callback


async def queue_button_job(app: telegram.BotPipeline, key: str) -> JobRow:
    async with app.sessions.begin() as db:
        job = await db.scalar(select(JobRow).where(JobRow.idempotency_key == key))
        assert job
        job.queue_name = app.queue
        return job


@pytest.mark.parametrize("mode", ["telegram", "expired", "offline"])
async def test_buttons_after_cleanup(
    bot_pipeline: telegram.BotPipelineFactory, tmp_path: Path, mode: str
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
    unavailable = False

    def source(_: httpx.Request) -> httpx.Response:
        if unavailable:
            return httpx.Response(404)
        return httpx.Response(200, headers={"content-type": "video/mp4"}, content=fake.video)

    app = bot_pipeline(source, fake, max_upload_bytes=100000)
    owner = uuid4().int % 10**10 + 10000
    url = f"https://media.example/{uuid4().hex}.mp4"
    request = await submitted(app, owner, url)
    await app.download_all(request)
    delivery = await app.queue_delivery(request)
    await app.send_one()
    result, items, _ = await app.delivery_rows(delivery)
    assert result.status == "sent" and len(items) == 1
    mid = items[0].telegram_message_id
    assert mid
    if mode != "telegram":
        fake.failures["getFile"] = [400, 404]
        async with app.sessions.begin() as db:
            await db.execute(
                text("""
                UPDATE telegram.action_tokens
                SET created_at=now()-interval '400 days', expires_at=now()-interval '393 days'
                WHERE delivery_id=:did
            """),
                {"did": delivery},
            )
    unavailable = mode == "offline"
    order = ("audio", "video_note") if mode == "expired" else ("video_note", "audio")
    for index, action in enumerate(order):
        async with app.sessions() as db:
            assert (await db.get_one(MediaAssetRow, items[0].asset_id)).state == "deleted"
            button = await db.scalar(
                select(TelegramActionTokenRow).where(
                    TelegramActionTokenRow.delivery_id == delivery,
                    TelegramActionTokenRow.action_kind == action,
                )
            )
            assert button
        key = "note:callback:" if action == "video_note" else "audio_send:"
        wrong = await tap(app, owner, mid + 99, button.token)
        callback = await tap(app, owner, mid, button.token)
        duplicate = await tap(app, owner, mid, button.token)
        job = await queue_button_job(app, key + callback)
        assert job.resource_class == "cpu"
        async with app.sessions() as db:
            assert not await db.scalar(
                select(JobRow.id).where(JobRow.idempotency_key.in_([key + duplicate, key + wrong]))
            )
            assert await db.get(TelegramActionTokenRow, button.id)
        await app.run_telegram_job(job.type)
        method = "sendVideoNote" if action == "video_note" else "sendAudio"
        assert not any(p.is_file() for p in app.storage.transient_root.rglob("*"))
        async with app.sessions() as db:
            current = await db.get(TelegramActionTokenRow, button.id)
        if unavailable:
            assert current and not fake.count(method)
            assert not fake.count("editMessageReplyMarkup")
            assert url in json.loads(fake.calls[-1][1])["text"]
            continue
        assert current is None
        assert fake.count(method) == 1
        assert url.encode() in next(body for name, body in fake.calls if name == method)
        edit = await queue_button_job(app, f"buttons:{button.id}")
        if mode == "expired" and index == 0:
            fake.failures["editMessageReplyMarkup"] = [429]
            await app.run_telegram_job(edit.type)
            await app.retry_now(edit.id)
        if mode == "telegram" and index == 1:
            fake.unchanged = True
        await app.run_telegram_job(edit.type)
        async with app.sessions() as db:
            assert (await db.get_one(JobRow, edit.id)).status == "succeeded"
        name, raw = fake.calls[-1]
        assert name == "editMessageReplyMarkup"
        data = json.loads(raw)
        assert data["chat_id"] == owner and data["message_id"] == mid
        labels = [b["text"] for row in data["reply_markup"]["inline_keyboard"] for b in row]
        assert labels == ([] if index else ["Кружочек" if action == "audio" else "Аудио"])
        assert fake.count(method) == 1
    assert fake.count("getFile") == 2 and not app.storage.root.exists()
    if mode == "expired":
        assert app.calls == [url] * 6
    if mode == "telegram":
        assert app.calls == [url] * 2


async def test_command_queues_and_positions(bot_pipeline: telegram.BotPipelineFactory) -> None:
    app = bot_pipeline(lambda _: httpx.Response(404), TelegramOnly())
    a = uuid4().int % 10**10 + 10000
    rid = await submitted(app, a, "https://media.example/one.png")
    second = await submitted(app, a + 1, "https://media.example/two.png")
    uid = await message(app, a + 1, "/queue")
    reply = await answer(app, uid)
    assert "место №" in reply and str(second)[-8:] in reply and str(rid)[-8:] not in reply
    update_id = uuid4().int % 10**12
    await app.ingress.accept(
        parse_update(
            {
                "update_id": update_id,
                "message": {
                    "message_id": 1,
                    "from": {"id": a, "is_bot": False, "first_name": "test"},
                    "chat": {"id": a, "type": "private"},
                    "text": "/queue",
                },
            }
        )
    )
    async with app.sessions() as db:
        for key in (f"telegram_update:default:{update_id}", f"telegram_response:default:{uid}"):
            assert (
                await db.scalar(select(JobRow.queue_name).where(JobRow.idempotency_key == key))
                == "commands"
            )


@pytest.mark.parametrize(
    "body,method",
    [
        ("/guide", "sendDocument"),
        ("/guide_md", "sendDocument"),
        ("/song Mango Mister Lambo", "sendMessage"),
        ("/song ## Mango\nMister Lambo. Альбом Mango", "sendAudio"),
    ],
)
async def test_guides_and_song_results(
    bot_pipeline: telegram.BotPipelineFactory,
    body: str,
    method: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from mybots.sources.songs import SongCatalog, Track

    async def results(self: SongCatalog, query: str) -> list[Track]:
        assert query == "mango mr lambo"
        return [Track("Mango", "Mr Lambo", "Deezer", "https://www.deezer.com/track/1130842062")]

    monkeypatch.setattr(SongCatalog, "search", results)
    fake = TelegramOnly()
    app = bot_pipeline(lambda _: httpx.Response(404), fake)
    owner = uuid4().int % 10**10 + 10000
    uid = uuid4().int % 10**12
    sender = {"id": owner, "is_bot": False, "first_name": "Anon"}
    chat = {"id": owner, "type": "private"}
    incoming: dict[str, object] = {"message_id": 2, "from": sender, "chat": chat, "text": body}
    if method == "sendAudio":
        incoming["reply_to_message"] = {
            "message_id": 1,
            "chat": chat,
            "from": sender,
            "audio": {"file_id": "personal_id"},
        }
    await app.router.handle(parse_update({"update_id": uid, "message": incoming}))
    async with app.sessions.begin() as session:
        job = await session.scalar(
            select(JobRow).where(JobRow.idempotency_key == f"telegram_response:default:{uid}")
        )
        assert job
        assert job.queue_name == ("songs" if body.startswith("/song") else "default")
        job.queue_name = app.queue
    await app.send_one()
    assert fake.count(method) == 1
    outgoing = next(b for m, b in fake.calls if m == method)
    if method == "sendDocument":
        assert (b"MyBots.md" if body.endswith("_md") else b"MyBots.txt") in outgoing
        assert b"/song" in outgoing and b"/mirroron" in outgoing
    else:
        data = json.loads(outgoing)
        caption = data.get("text") or data["caption"]
        assert "Источник" in caption and "deezer.com/track/1130842062" in caption
        if method == "sendAudio":
            assert data["audio"] == "personal_id"


@pytest.mark.parametrize("telegram_only", [True, False])
async def test_reel_quality_per_request_uses_fresh_public_link(
    bot_pipeline: telegram.BotPipelineFactory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    telegram_only: bool,
) -> None:
    monkeypatch.setenv("APP_TELEGRAM_ONLY", str(telegram_only).lower())
    load_settings.cache_clear()
    shortcode = uuid4().hex[:12]
    url = f"https://www.instagram.com/reel/{shortcode}/"
    movie = tmp_path / "sample.mp4"
    await create_mp4_fixture(movie, "green")
    clip = await asyncio.to_thread(movie.read_bytes)
    paths: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        return httpx.Response(200, headers={"content-type": "video/mp4"}, content=clip)

    runner = FixtureRunner(video(shortcode), video(shortcode), video(shortcode))
    fake = TelegramOnly()
    app = bot_pipeline(respond, fake, max_upload_bytes=100_000, instagram_runner=runner)
    app.handler.ffmpeg = FfmpegRunner()
    owner = uuid4().int % 10**10 + 10000
    first_id = None
    for suffix, variant in (
        (" @fast @file", "instagram_video_file_small"),
        (" h @file", "instagram_video_file_high"),
    ):
        rid = await submitted(app, owner, url + suffix)
        await app.download_all(rid)
        await app.run_one_asset()
        did = await app.queue_delivery(rid)
        await app.send_one()
        result, items, _ = await app.delivery_rows(did)
        assert result.status == "sent" and len(items) == 1
        async with app.sessions() as db:
            asset = await db.get_one(MediaAssetRow, items[0].asset_id)
            assert asset.variant_key == variant
            if first_id is None:
                first_id = asset.id
            else:
                assert asset.id != first_id
    if not telegram_only:
        rid = await submitted(app, owner, url + " @file @s")
        await app.download_all(rid)
        did = await app.queue_delivery(rid)
        await app.send_one()
        result, items, _ = await app.delivery_rows(did)
        assert result.status == "sent" and [item.asset_id for item in items] == [first_id]
    assert paths == ["/clip-low.mp4", "/clip.mp4"]
    assert len(runner.calls) == fake.count("sendDocument") == (2 if telegram_only else 3)


@pytest.mark.parametrize(
    ("suffix", "shape", "expected"),
    [
        ("", "1600x900", (1280, 720)),
        (" @s", "900x1600", (360, 640)),
        (" @max", "1600x900", (1600, 900)),
        (" @h", "640x360", (640, 360)),
    ],
)
async def test_direct_video_quality_and_audio(
    bot_pipeline: telegram.BotPipelineFactory,
    tmp_path: Path,
    suffix: str,
    shape: str,
    expected: tuple[int, int],
) -> None:
    path = tmp_path / "input.mp4"
    ffmpeg = FfmpegRunner()
    await ffmpeg.run(
        [
            "-f",
            "lavfi",
            "-i",
            f"color=c=blue:s={shape}:d=1:r=5",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=d=1",
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            str(path),
        ]
    )
    clip = await asyncio.to_thread(path.read_bytes)
    fake = TelegramOnly()
    app = bot_pipeline(
        lambda _: httpx.Response(200, headers={"content-type": "video/mp4"}, content=clip),
        fake,
        max_upload_bytes=200_000,
    )
    app.handler.ffmpeg = ffmpeg
    app.handler.video = VideoEngine()
    owner = uuid4().int % 10**10 + 10000
    url = f"https://media.example/{uuid4().hex}.mp4"
    rid = await submitted(app, owner, url + suffix)
    await app.download_all(rid)
    did = await app.queue_delivery(rid)
    await app.send_one()
    delivery, items, _ = await app.delivery_rows(did)
    assert delivery.status == "sent" and len(items) == 1
    async with app.sessions() as db:
        asset = await db.get_one(MediaAssetRow, items[0].asset_id)
        assert (asset.width, asset.height) == expected
        assert asset.audio_codec == "aac"
    (body,) = [body for method, body in fake.calls if method == "sendVideo"]
    assert url.encode() in body and "Источник".encode() in body


async def test_circle_suffix_overrides_file_default_in_private_chat(
    bot_pipeline: telegram.BotPipelineFactory, tmp_path: Path
) -> None:
    path = tmp_path / "source.mp4"
    await create_mp4_fixture(path, "blue")
    fake = VideoTelegram(path.read_bytes())
    app = bot_pipeline(
        lambda _: httpx.Response(200, headers={"content-type": "video/mp4"}, content=fake.video),
        fake,
        max_upload_bytes=100_000,
    )
    owner = uuid4().int % 10**10 + 10000
    await message(app, owner, "/fileon")
    url = f"https://media.example/{uuid4().hex}.mp4"
    rid = await submitted(app, owner, f"{url} @c")
    await app.download_all(rid)
    did = await app.queue_delivery(rid)
    await app.send_one()
    delivery, items, _ = await app.delivery_rows(did)
    assert delivery.status == "sent" and delivery.kind == "video_note"
    assert len(items) == 1 and items[0].status == "sent"
    assert fake.count("sendVideo") == fake.count("sendDocument") == 0
    (body,) = [data for method, data in fake.calls if method == "sendVideoNote"]
    markup = body.split(b'name="reply_markup"\r\n\r\n', 1)[1].split(b"\r\n", 1)[0]
    assert json.loads(markup)["inline_keyboard"] == [[{"text": "Источник", "url": url}]]
    async with app.sessions() as db:
        assert (await db.get_one(MediaAssetRow, items[0].asset_id)).state == "deleted"


async def test_old_album_button_recovers_same_slide_after_reorder(
    bot_pipeline: telegram.BotPipelineFactory, tmp_path: Path
) -> None:
    path = tmp_path / "movie.mp4"
    await create_mp4_fixture(path, "red")
    fake = VideoTelegram(path.read_bytes())
    code = uuid4().hex[:12]
    url = f"https://www.instagram.com/p/{code}/"
    left, right = video("left", acodec="none"), video("right", acodec="none")
    for name, row in (("left", left), ("right", right)):
        row["formats"][1]["url"] = f"https://scontent.cdninstagram.com/{name}.mp4"
    old = {"id": code, "_type": "playlist", "entries": [left, right]}
    updated = {**old, "entries": [right, left]}
    runner = FixtureRunner(old, old, updated, updated)
    app = bot_pipeline(
        lambda _: httpx.Response(200, headers={"content-type": "video/mp4"}, content=fake.video),
        fake,
        max_upload_bytes=100_000,
        instagram_runner=runner,
    )
    owner = uuid4().int % 10**10 + 10000
    rid = await submitted(app, owner, url)
    await app.download_all(rid)
    await app.run_one_asset()
    await app.run_one_asset()
    did = await app.queue_delivery(rid)
    await app.send_one()
    _, items, _ = await app.delivery_rows(did)
    assert len(items) == 2
    await app.send_one()
    async with app.sessions.begin() as db:
        mid = await db.scalar(
            select(DeliveryRow.telegram_message_id).where(
                DeliveryRow.idempotency_key == f"telegram_album_actions:{did}"
            )
        )
        assert mid and mid != items[0].telegram_message_id
        button = await db.scalar(
            select(TelegramActionTokenRow).where(
                TelegramActionTokenRow.delivery_id == did,
                TelegramActionTokenRow.action_kind == "video_note",
                TelegramActionTokenRow.asset_id == items[1].asset_id,
            )
        )
        assert button
        # Before stable slide IDs were saved on transient items, only the fetch job had one.
        await db.execute(
            text("UPDATE media.media_items SET metadata='{}' WHERE id=:id"),
            {"id": button.media_item_id},
        )
    fake.failures["getFile"] = [400]
    cb = await tap(app, owner, mid, button.token)
    await queue_button_job(app, "note:callback:" + cb)
    await app.send_one()
    assert fake.count("sendVideoNote") == 1 and app.calls[-1].endswith("/right.mp4")
    await queue_button_job(app, f"buttons:{button.id}")
    await app.run_telegram_job("telegram_buttons")
    name, raw = fake.calls[-1]
    assert name == "editMessageReplyMarkup"
    data = json.loads(raw)
    assert data["message_id"] == mid
    assert [b["text"] for row in data["reply_markup"]["inline_keyboard"] for b in row] == [
        "Кружочек 1"
    ]
