"""Real playlist size failure and durable reservation cleanup."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from sqlalchemy import select

from mybots.bootstrap import Runtime
from mybots.config import load_settings
from mybots.db.models.downloads import DownloadRequestItemRow, DownloadRequestRow
from mybots.db.models.jobs import JobRow
from mybots.db.models.media import MediaAssetRow, MediaOriginRow
from mybots.db.repositories.users import UserRepositoryImpl
from mybots.downloads.models import DownloadAction, DownloadRequestCreateInput


@pytest.mark.live
@pytest.mark.integration
async def test_real_playlist_total_limit_cleans_pending_assets(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    database_url = os.getenv("MYBOTS_TEST_DATABASE_URL")
    if not database_url or not os.getenv("MYBOTS_YOUTUBE_LIVE_TEST_URL"):
        pytest.skip("MYBOTS_TEST_DATABASE_URL and MYBOTS_YOUTUBE_LIVE_TEST_URL required")
    parsed = urlsplit(database_url)
    monkeypatch.setenv("POSTGRES_HOST", parsed.hostname or "")
    monkeypatch.setenv("POSTGRES_PORT", str(parsed.port or 5432))
    monkeypatch.setenv("POSTGRES_USER", parsed.username or "")
    monkeypatch.setenv("POSTGRES_PASSWORD", parsed.password or "")
    monkeypatch.setenv("POSTGRES_DB", parsed.path.lstrip("/"))
    media_root = Path(os.getenv("MYBOTS_YOUTUBE_LIVE_MEDIA_ROOT", str(tmp_path / "media")))
    monkeypatch.setenv("MEDIA_ROOT", str(media_root))
    monkeypatch.setenv("MEDIA_TEMP_ROOT", str(media_root.parent / "tmp"))
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")
    monkeypatch.setenv("YOUTUBE_MAX_PLAYLIST_ITEMS", "5")
    monkeypatch.setenv("YOUTUBE_MAX_ASSET_BYTES", "15000000")
    monkeypatch.setenv("YOUTUBE_MAX_TOTAL_BYTES_PER_ITEM", "20000000")
    load_settings.cache_clear()
    runtime = await Runtime.create()
    try:
        playlist_url = os.getenv(
            "MYBOTS_YOUTUBE_LIVE_PLAYLIST_URL",
            "https://www.youtube.com/playlist?list=PLyJ4HIRjkvqw6jv1EfTgMmXBiDnpiqP7c",
        )
        async with runtime.session_factory() as session:
            async with session.begin():
                user = await UserRepositoryImpl().create_user(session)
                result = await runtime.download_service.create_request(
                    session,
                    DownloadRequestCreateInput(
                        user_id=user.id,
                        raw_input=playlist_url,
                        requested_action=DownloadAction.ALL,
                    ),
                )
                request_id = result.request.id
        for _ in range(300):
            async with runtime.session_factory() as session:
                request = await session.get_one(DownloadRequestRow, request_id)
                if request.status in {"failed", "completed"}:
                    assert request.status == "failed"
                    job = (
                        await session.execute(
                            select(JobRow).where(
                                JobRow.request_id == request_id, JobRow.type == "download"
                            )
                        )
                    ).scalar_one()
                    assert job.last_error_code == "collection_size_limit_exceeded"
                    states = (
                        (
                            await session.execute(
                                select(MediaAssetRow.state)
                                .join(
                                    MediaOriginRow,
                                    MediaOriginRow.media_item_id == MediaAssetRow.media_item_id,
                                )
                                .join(
                                    DownloadRequestItemRow,
                                    DownloadRequestItemRow.id == MediaOriginRow.request_item_id,
                                )
                                .where(DownloadRequestItemRow.request_id == request_id)
                            )
                        )
                        .scalars()
                        .all()
                    )
                    assert len(states) == 5
                    assert "creating" not in states
                    assert "failed" in states
                    break
            await asyncio.sleep(0.5)
        else:
            pytest.fail("real playlist size failure did not settle within 150 seconds")
    finally:
        await runtime.close()
        load_settings.cache_clear()
