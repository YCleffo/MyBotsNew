"""Real YouTube download and real Telegram upload through the durable runtime."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from sqlalchemy import select

from mybots.bootstrap import Runtime
from mybots.config import load_settings
from mybots.db.models.delivery import DeliveryItemRow, DeliveryRow
from mybots.db.models.downloads import DownloadRequestItemRow, DownloadRequestRow
from mybots.db.models.jobs import JobRow
from mybots.db.models.media import MediaCollectionRow
from mybots.db.repositories.users import UserRepositoryImpl
from mybots.downloads.models import DownloadAction, DownloadRequestCreateInput


@pytest.mark.live
@pytest.mark.integration
async def test_real_youtube_video_audio_thumbnail_reach_telegram(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    database_url = os.getenv("MYBOTS_TEST_DATABASE_URL")
    video_url = os.getenv("MYBOTS_YOUTUBE_LIVE_TEST_URL")
    chat_id = os.getenv("MYBOTS_TELEGRAM_LIVE_CHAT_ID")
    if not database_url or not video_url or not chat_id or not os.getenv("TELEGRAM_BOT_TOKEN"):
        pytest.skip("test database, YouTube URL, Telegram chat ID and bot token required")
    telegram_chat_id = int(chat_id)
    parsed = urlsplit(database_url)
    monkeypatch.setenv("POSTGRES_HOST", parsed.hostname or "")
    monkeypatch.setenv("POSTGRES_PORT", str(parsed.port or 5432))
    monkeypatch.setenv("POSTGRES_USER", parsed.username or "")
    monkeypatch.setenv("POSTGRES_PASSWORD", parsed.password or "")
    monkeypatch.setenv("POSTGRES_DB", parsed.path.lstrip("/"))
    media_root = Path(os.getenv("MYBOTS_YOUTUBE_LIVE_MEDIA_ROOT", str(tmp_path / "media")))
    monkeypatch.setenv("MEDIA_ROOT", str(media_root))
    monkeypatch.setenv("MEDIA_TEMP_ROOT", str(media_root.parent / "tmp"))
    if os.getenv("MYBOTS_TELEGRAM_LIVE_USE_LOCAL", "1") == "1":
        default_local_api = (
            "http://127.0.0.1:8081" if os.name == "nt" else "http://host.docker.internal:8081"
        )
        monkeypatch.setenv(
            "TELEGRAM_BOT_API_BASE_URL",
            os.getenv("MYBOTS_TELEGRAM_LIVE_LOCAL_BASE_URL", default_local_api),
        )
        monkeypatch.setenv("TELEGRAM_BOT_API_LOCAL_MODE", "true")
        monkeypatch.setenv("TELEGRAM_MAX_UPLOAD_BYTES", "2000000000")
    else:
        # Explicit cloud test endpoint, used only when requested by the test operator.
        monkeypatch.setenv("TELEGRAM_BOT_API_BASE_URL", "https://api.telegram.org")
        monkeypatch.setenv("TELEGRAM_BOT_API_LOCAL_MODE", "false")
        monkeypatch.setenv("TELEGRAM_MAX_UPLOAD_BYTES", "49000000")
    monkeypatch.setenv("YOUTUBE_MAX_PLAYLIST_ITEMS", "5")
    monkeypatch.setenv("YOUTUBE_MAX_ASSET_BYTES", "15000000")
    monkeypatch.setenv("YOUTUBE_MAX_TOTAL_BYTES_PER_ITEM", "100000000")
    load_settings.cache_clear()
    runtime = await Runtime.create()
    assert runtime.settings.telegram.bot_token is not None
    try:
        shorts_url = os.environ.get(
            "MYBOTS_YOUTUBE_LIVE_SHORTS_URL", "https://www.youtube.com/shorts/18NGQq7p3LY"
        )
        playlist_url = os.environ.get(
            "MYBOTS_YOUTUBE_LIVE_PLAYLIST_URL",
            "https://www.youtube.com/playlist?list=PLyJ4HIRjkvqw6jv1EfTgMmXBiDnpiqP7c",
        )
        cases = (
            (video_url, DownloadAction.VIDEO, "video", 1),
            (video_url, DownloadAction.AUDIO, "audio", 1),
            (video_url, DownloadAction.IMAGE, "photo", 1),
            (shorts_url, DownloadAction.VIDEO, "video", 1),
            (playlist_url, DownloadAction.ALL, "media_group", 5),
        )
        if os.getenv("MYBOTS_TELEGRAM_LIVE_EXTRA_ONLY") == "1":
            cases = cases[3:]
        if os.getenv("MYBOTS_TELEGRAM_LIVE_PLAYLIST_ONLY") == "1":
            cases = cases[4:]
        for url, action, expected_kind, expected_count in cases:
            async with runtime.session_factory() as session:
                async with session.begin():
                    user = await UserRepositoryImpl().create_user(session)
                    result = await runtime.download_service.create_request(
                        session,
                        DownloadRequestCreateInput(
                            user_id=user.id,
                            raw_input=url,
                            requested_action=action,
                        ),
                    )
                    request_id = result.request.id
                    delivery = await runtime.delivery_service.create_telegram_intent(
                        session,
                        user_id=user.id,
                        chat_id=None,
                        telegram_chat_id=telegram_chat_id,
                        reply_to_message_id=None,
                        message_thread_id=None,
                        download_request_id=request_id,
                    )
                    delivery_id = delivery.id
            for _ in range(600):
                async with runtime.session_factory() as session:
                    row = await session.get(DeliveryRow, delivery_id)
                    assert row is not None
                    if row.status == "sent":
                        request = await session.get_one(DownloadRequestRow, request_id)
                        assert request.status == "completed"
                        assert row.kind == expected_kind
                        items = (
                            (
                                await session.execute(
                                    select(DeliveryItemRow).where(
                                        DeliveryItemRow.delivery_id == delivery_id
                                    )
                                )
                            )
                            .scalars()
                            .all()
                        )
                        assert len(items) == expected_count
                        assert sorted(item.position for item in items) == list(
                            range(1, expected_count + 1)
                        )
                        assert all(item.status == "sent" for item in items)
                        assert all(item.telegram_message_id for item in items)
                        assert all(item.telegram_file_id for item in items)
                        if url == playlist_url:
                            collections = (
                                (
                                    await session.execute(
                                        select(MediaCollectionRow).where(
                                            MediaCollectionRow.request_item_id.in_(
                                                select(DownloadRequestItemRow.id).where(
                                                    DownloadRequestItemRow.request_id == request_id
                                                )
                                            )
                                        )
                                    )
                                )
                                .scalars()
                                .all()
                            )
                            assert len(collections) == 1
                            assert collections[0].kind == "playlist"
                        break
                    if row.status == "failed":
                        job = await session.get(JobRow, row.job_id) if row.job_id else None
                        pytest.fail(
                            f"Telegram {action.value} failed: "
                            f"{row.last_error_code or (job.last_error_code if job else None)}"
                        )
                await asyncio.sleep(0.5)
            else:
                pytest.fail(f"Telegram {action.value} was not delivered within 300 seconds")
    finally:
        await runtime.close()
        load_settings.cache_clear()
