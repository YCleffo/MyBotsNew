"""Durable audio delivery and Telegram file-ID reuse against PostgreSQL."""

from __future__ import annotations

import asyncio
import os
import uuid
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from mybots.db.models.delivery import TelegramFileCacheRow
from mybots.db.models.media import MediaItemRow
from mybots.jobs.models import Job, JobExecutionContext, JobResourceClass, JobStatus
from mybots.media.audio_delivery import AudioDeliveryJobHandler
from mybots.media.derivation import AudioDerivationJobHandler
from mybots.telegram.errors import TelegramApiError
from mybots.telegram.gateway import TelegramGateway
from tests.integration.test_media_pipeline_e2e import PNG, Pipeline


def image_response(_request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, headers={"content-type": "image/png"}, content=PNG)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_audio_delivery_caches_file_id_and_recovers_invalid_cache(tmp_path: Path) -> None:
    url = os.getenv("MYBOTS_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Disposable PostgreSQL is required")
    engine = create_async_engine(url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    app = Pipeline(
        sessions,
        tmp_path,
        image_response,
    )
    try:
        request_id, _ = await app.create("https://media.example/audio-action.png")
        await app.run_one()
        rows = await app.rows(request_id)
        media_item_id = rows["media"][0].id
        storage_key = f"assets/{media_item_id}/audio_standard.m4a"
        path = app.storage.resolve_path(storage_key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"audio-fixture")
        async with sessions() as session:
            async with session.begin():
                item = await session.get_one(MediaItemRow, media_item_id)
                item.title = "Sounds of Mars"
                item.author_name = "NASA"
                item.duration_ms = 89_000
                asset = await app.media.repository.reserve_asset(
                    session,
                    media_item_id,
                    "audio:standard",
                    storage_key,
                    "audio",
                    "audio",
                    "audio",
                )
                await app.media.repository.mark_asset_available(
                    session,
                    asset.id,
                    size_bytes=path.stat().st_size,
                    sha256="0" * 64,
                    mime_type="audio/mp4",
                )

        gateway = AsyncMock()
        gateway.send_audio.return_value = {"audio": {"file_id": "first-file-id"}}
        gateway.send_audio_by_file_id.return_value = {"audio": {"file_id": "first-file-id"}}
        handler = AudioDeliveryJobHandler(sessions, cast(TelegramGateway, gateway), app.storage)
        context = JobExecutionContext(
            Job(
                id=uuid.uuid4(),
                type="audio_send",
                resource_class=JobResourceClass.TELEGRAM,
                status=JobStatus.RUNNING,
                idempotency_key=uuid.uuid4().hex,
                owner_user_id=rows["request"].user_id,
                request_id=request_id,
            ),
            attempt_no=1,
            worker_id="audio-test",
            lease_token="test-lease",
        )
        payload: dict[str, object] = {"media_item_id": str(media_item_id), "chat_id": 123}
        assert (await handler.execute(context, payload)).success
        async with sessions() as session:
            cache = await session.get(TelegramFileCacheRow, asset.id)
            assert cache is not None and cache.file_id == "first-file-id"

        assert (await handler.execute(context, payload)).success
        caption = 'Источник: <a href="https://media.example/audio-action.png">Generic Web</a>'
        gateway.send_audio.assert_awaited_once_with(
            123, path, caption=caption, duration=89, title="Sounds of Mars", performer="NASA"
        )
        gateway.send_audio_by_file_id.assert_awaited_once_with(
            123,
            "first-file-id",
            caption=caption,
            duration=89,
            title="Sounds of Mars",
            performer="NASA",
        )

        gateway.send_audio_by_file_id.side_effect = TelegramApiError(400, "wrong file identifier")
        gateway.send_audio.return_value = {"audio": {"file_id": "replacement-file-id"}}
        assert (await handler.execute(context, payload)).success
        assert gateway.send_audio.await_count == 2
        async with sessions() as session:
            cache = await session.get(TelegramFileCacheRow, asset.id)
            assert cache is not None and cache.file_id == "replacement-file-id"
    finally:
        await engine.dispose()


@pytest.mark.integration
@pytest.mark.asyncio
async def test_audio_derivation_uses_ffmpeg_and_reuses_persisted_asset(tmp_path: Path) -> None:
    url = os.getenv("MYBOTS_TEST_DATABASE_URL")
    if not url:
        pytest.skip("Disposable PostgreSQL is required")
    engine = create_async_engine(url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    app = Pipeline(
        sessions,
        tmp_path,
        image_response,
    )
    try:
        request_id, _ = await app.create("https://media.example/derive-audio.png")
        await app.run_one()
        media_item_id = (await app.rows(request_id))["media"][0].id
        video_key = f"assets/{media_item_id}/source_video.mp4"
        video_path = app.storage.resolve_path(video_key)
        video_path.parent.mkdir(parents=True, exist_ok=True)
        process = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=blue:s=16x16:r=1",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=44100",
            "-t",
            "1",
            "-c:v",
            "mpeg4",
            "-c:a",
            "aac",
            "-y",
            str(video_path),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await process.communicate()
        assert process.returncode == 0, stderr.decode(errors="replace")
        async with sessions() as session:
            async with session.begin():
                source = await app.media.repository.reserve_asset(
                    session,
                    media_item_id,
                    "source_video",
                    video_key,
                    "original",
                    "original",
                    "video",
                )
                await app.media.repository.mark_asset_available(
                    session,
                    source.id,
                    size_bytes=video_path.stat().st_size,
                    sha256="0" * 64,
                    mime_type="video/mp4",
                )
        handler = AudioDerivationJobHandler(sessions, app.storage, app.media)
        context = JobExecutionContext(
            Job(
                id=uuid.uuid4(),
                type="audio_derivation",
                resource_class=JobResourceClass.CPU,
                status=JobStatus.RUNNING,
                idempotency_key=uuid.uuid4().hex,
            ),
            attempt_no=1,
            worker_id="audio-test",
            lease_token="test-lease",
        )
        payload: dict[str, object] = {"media_item_id": str(media_item_id)}
        result = await handler.execute(context, payload)
        assert result.success and result.data["derived"] is True
        result_again = await handler.execute(context, payload)
        assert result_again.success and result_again.data["reused"] is True
        assert app.storage.resolve_path(f"assets/{media_item_id}/audio_standard.m4a").is_file()
    finally:
        await engine.dispose()
